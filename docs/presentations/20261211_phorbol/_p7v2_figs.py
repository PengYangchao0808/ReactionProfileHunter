# -*- coding: utf-8 -*-
"""P07 v2 · 高清文献核心子图 + 五个统一科研风格自主创新 SVG（真实数据驱动）。

用法：python _p7v2_figs.py
输出：assets/literature/p7v2_lit01..04_*.png（高 DPI 原生裁剪，统一白底，不放大低分图）
      assets/literature/p7v2_svgs.json（lit05 Jorner 忠实矢量重绘 + 五个自主创新 SVG）
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pymupdf
from PIL import Image, ImageDraw
from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D

HERE = Path(__file__).resolve().parent
LIT = HERE / "assets" / "literature"
DATA = json.loads((LIT / "p7v2_figure_data.json").read_text(encoding="utf-8"))

INK, TEAL, TEAL_DK = "#142F39", "#08766E", "#07625B"
MINT, MINT2, BORDER, MUTE = "#E3F2EE", "#F3FAF8", "#CBDDD9", "#4B5F6B"
BROWN, BROWN_BG = "#A35D43", "#F8ECE6"
AMBER, AMBER_BG = "#B45309", "#FDF1DF"
PURPLE, PURPLE_BG = "#6D28D9", "#F3EEFC"
WHITE = "#FFFFFF"
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"
MATH = "'Cambria Math',Cambria,'Times New Roman',serif"


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def tx(x, y, s, size=15, fill=INK, weight=700, anchor="start", family=FONT, italic=False):
    st = ' font-style="italic"' if italic else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}" font-family="{family}"{st}>{esc(s)}</text>')


def rect(x, y, w, h, fill=WHITE, stroke=BORDER, rx=8, sw=1.3, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


def ln(x1, y1, x2, y2, stroke=TEAL, sw=2.0, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{d}/>'


def arrow_def(mid, color):
    return (f'<marker id="{mid}" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto" '
            f'markerUnits="userSpaceOnUse"><path d="M0 0.8L7.2 4L0 7.2Z" fill="{color}"/></marker>')


def wrap(inner, w, h, defs=""):
    d = f"<defs>{defs}</defs>" if defs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" fill="none" font-family="{FONT}" aria-hidden="true">{d}{inner}</svg>'


# ====================================================================== 1. 文献核心子图（01-04）
def save_canvas(im: Image.Image, name: str, aspect: float, pad: float = 0.015, bg=(255, 255, 255)):
    w, h = im.size
    w2, h2 = round(w * (1 + 2 * pad)), round(h * (1 + 2 * pad))
    cw, ch = (w2, round(w2 / aspect)) if w2 / h2 > aspect else (round(h2 * aspect), h2)
    c = Image.new("RGB", (cw, ch), bg)
    c.paste(im, ((cw - w) // 2, (ch - h) // 2))
    c.save(LIT / name, optimize=True)
    print(f"{name}: crop {w}x{h} -> {c.size[0]}x{c.size[1]}")


def literature_figures():
    # 01 OpenChemIE Fig. 1 (p.3): 反应模板图 + 表格绑定（450 DPI 原生矢量渲染）
    d1 = pymupdf.open(str(LIT / "openchemie.pdf"))
    p1 = d1[2].get_pixmap(dpi=450, clip=pymupdf.Rect(182, 78, 466, 240), alpha=False)
    save_canvas(Image.frombytes("RGB", [p1.width, p1.height], p1.samples), "p7v2_lit01_openchemie_fig1.png", 1.72, 0.012)

    # 02 FlowER Fig. 1b (p.4): 电子流弯箭头预测（1200 DPI 原生矢量渲染）
    d2 = pymupdf.open(str(LIT / "flower.pdf"))
    p2 = d2[3].get_pixmap(dpi=1200, clip=pymupdf.Rect(142, 202.5, 206.5, 236.5), alpha=False)
    save_canvas(Image.frombytes("RGB", [p2.width, p2.height], p2.samples), "p7v2_lit02_flower_fig1b.png", 1.72, 0.02)

    # 03 Stuyver Fig. 1b + 1d (p.2): ΔG‡ 分布 + ΔG‡ vs ΔGr 二维核密度图（550 DPI）
    d3 = pymupdf.open(str(LIT / "stuyver.pdf"))
    pg = d3[1]
    pb = pg.get_pixmap(dpi=550, clip=pymupdf.Rect(102, 449, 232, 558), alpha=False)
    pd = pg.get_pixmap(dpi=550, clip=pymupdf.Rect(396, 449, 534, 558), alpha=False)
    ib = Image.frombytes("RGB", [pb.width, pb.height], pb.samples)
    id_ = Image.frombytes("RGB", [pd.width, pd.height], pd.samples)
    comb = Image.new("RGB", (ib.width + 18 + id_.width, max(ib.height, id_.height)), "white")
    comb.paste(ib, (0, 0))
    comb.paste(id_, (ib.width + 18, 0))
    save_canvas(comb, "p7v2_lit03_stuyver_fig1bd.png", 1.95, 0.012)

    # 04 Reid & Sigman Nature 2019 Fig. 1 Panel 2（2144px 出版社原图精准裁剪 + 均匀灰底置白，保护灰/蓝球渐变）
    src = Image.open(LIT / "sigman_2019_fig1.jpg").convert("RGB")
    w, h = src.size
    im = src.crop((round(w * 0.517), round(h * 0.305), round(w * 0.865), round(h * 0.545)))
    bg = im.getpixel((10, 10))
    dr = ImageDraw.Draw(im)
    dr.rectangle((0, im.height - 95, 28, im.height), fill=bg)          # 清除左下角入箭头残端
    dr.rectangle((im.width - 118, 0, im.width, 56), fill=bg)            # 清除右上截断字
    px = im.load()
    W, H = im.size
    near = lambda c: abs(c[0] - bg[0]) <= 18 and abs(c[1] - bg[1]) <= 18 and abs(c[2] - bg[2]) <= 18
    # 顶部标题文字区域（y < 68）不含立体球，直接把闭合字母（o/b/d/e/a）内腔的均匀灰也置白
    for y in range(min(68, H)):
        for x in range(W):
            if near(px[x, y]):
                px[x, y] = (255, 255, 255)
    # 其余区域做连通域洪水填充（外背景 + 右侧 BINOL 萘环内腔），完全不动左侧立体球渐变
    seen = bytearray(W * H)
    q = []
    for x in range(W):
        for y in (0, H - 1):
            if near(px[x, y]) and not seen[y * W + x]:
                q.append((x, y)); seen[y * W + x] = 1
    for y in range(H):
        for x in (0, W - 1):
            if near(px[x, y]) and not seen[y * W + x]:
                q.append((x, y)); seen[y * W + x] = 1
    for y in range(round(H * 0.28), H, 4):
        for x in range(round(W * 0.48), W, 4):
            if not seen[y * W + x] and near(px[x, y]):
                q.append((x, y)); seen[y * W + x] = 1
    while q:
        x, y = q.pop()
        px[x, y] = (255, 255, 255)
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < W and 0 <= ny < H and not seen[ny * W + nx] and near(px[nx, ny]):
                seen[ny * W + nx] = 1
                q.append((nx, ny))
    save_canvas(im, "p7v2_lit04_sigman_fig1.png", 1.95, 0.015)


# ====================================================================== 2. 文献 05（Jorner 2021 Fig. 2d 忠实矢量重绘）
def svg_lit05():
    # 忠实还原 Jorner et al., Chem. Sci. 2021, Fig. 2d（Hybrid models = Mechanistic DFT + QSRR 四柱条）
    s = [
        rect(6, 6, 320, 176, WHITE, "#334155", rx=4, sw=1.4),
        tx(166, 28, "Hybrid models", 17, "#0F172A", 800, "middle", "Arial,sans-serif"),
        # 左半：Mechanistic DFT
        tx(76, 52, "Mechanistic DFT", 14, "#1E293B", 700, "middle", "Arial,sans-serif"),
        # 经典能垒阶梯（Reactants -> Transition state，与原图 Fig. 2d 构图一致）
        ln(20, 146, 56, 146, "#1E293B", 2.0),
        ln(56, 146, 86, 84, "#1E293B", 1.8, "4 3"),
        ln(86, 84, 128, 84, "#1E293B", 2.0),
        tx(38, 165, "Reactants", 13, "#334155", 600, "middle", "Arial,sans-serif"),
        tx(104, 75, "Transition state", 12.5, "#334155", 600, "middle", "Arial,sans-serif"),
        # 简易芳香底物示意（对应原图 SNAr 球棍占位）
        '<polygon points="24,104 34,98 44,104 44,116 34,122 24,116" stroke="#334155" stroke-width="1.6" fill="#F1F5F9"/>',
        '<circle cx="34" cy="110" r="4.5" stroke="#334155" stroke-width="1.1" fill="none"/>',
        ln(34, 98, 34, 90, "#0F766E", 1.8),
        '<circle cx="34" cy="88" r="2.8" fill="#0F766E"/>',
        # 中间加号
        tx(152, 52, "+", 16, "#0F172A", 800, "middle", "Arial,sans-serif"),
        tx(152, 122, "+", 20, "#0F172A", 800, "middle", "Arial,sans-serif"),
        # 右半：QSRR 水平柱状图（严格对应原图 4 项与相对长度）
        tx(242, 52, "QSRR", 14, "#1E293B", 700, "middle", "Arial,sans-serif"),
    ]
    # 垂直虚线网格（x=242, 268, 294, 316）
    for gx in (242, 268, 294, 316):
        s.append(ln(gx, 66, gx, 166, "#94A3B8", 1.0, "3 3"))
    bars = [
        ("TS charge", 32),
        ("Sterics", 44),
        ("DFT barrier", 70),
        ("Electrophilicity", 54),
    ]
    y0 = 72
    for lab, bw in bars:
        s.append(tx(237, y0 + 13, lab, 12, "#1E293B", 600, "end", "Arial,sans-serif"))
        s.append(f'<rect x="242" y="{y0}" width="{bw}" height="16" rx="1.5" fill="#1D4ED8"/>')
        y0 += 24
    return wrap("".join(s), 332, 188)


# ====================================================================== 3. RDKit 真实分子矢量片段
def rdkit_fragment(smiles: str, bond_len: int = 30, hl_atoms=(), hl_atom_colors=None, hl_bonds=(), bond_colors=None, lw=2.6):
    mol = Chem.MolFromSmiles(smiles)
    assert mol is not None, smiles
    rdDepictor.SetPreferCoordGen(True)
    rdDepictor.Compute2DCoords(mol)
    conf = mol.GetConformer()
    xs = [conf.GetAtomPosition(i).x for i in range(mol.GetNumAtoms())]
    ys = [conf.GetAtomPosition(i).y for i in range(mol.GetNumAtoms())]
    w = int((max(xs) - min(xs)) * bond_len + bond_len * 2.8)
    h = int((max(ys) - min(ys)) * bond_len + bond_len * 2.8)
    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    o = d.drawOptions()
    o.bondLineWidth = lw
    o.fixedBondLength = bond_len
    o.padding = 0.04
    o.setBackgroundColour((1, 1, 1))
    o.useBWAtomPalette()
    o.setAtomPalette({6: (0.08, 0.18, 0.22), 7: (0.08, 0.18, 0.22), 8: (0.08, 0.18, 0.22)})
    o.baseFontSize = 0.68
    o.minFontSize = 15
    rdMolDraw2D.PrepareAndDrawMolecule(
        d, mol, highlightAtoms=list(hl_atoms), highlightAtomColors=hl_atom_colors or {},
        highlightBonds=list(hl_bonds), highlightBondColors=bond_colors or {},
        highlightAtomRadii={i: 0.34 for i in hl_atoms})
    d.FinishDrawing()
    svg = d.GetDrawingText()
    vb = re.search(r"viewBox='0 0 ([\d.]+) ([\d.]+)'", svg)
    inner = svg.split("<!-- END OF HEADER -->", 1)[1].rsplit("</svg>", 1)[0]
    inner = re.sub(r"<rect[^>]*>\s*</rect>", "", inner, count=1)
    return inner, float(vb.group(1)), float(vb.group(2))


def nest(frag, x, y, w, h):
    inner, vw, vh = frag
    return f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="0 0 {vw:g} {vh:g}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'


TE = (0.03, 0.45, 0.41)
PU = (0.43, 0.16, 0.85)
BL = (0.12, 0.34, 0.72)


# ====================================================================== 4. 五个自主创新科学 SVG（统一 324 × 280）
def svg_E(E):
    """01 RPH-E：真实 ChemEx 审计案例（DOI 10.1039/b800840j · real_nitrone_001）"""
    sub = rdkit_fragment(E["substrate_smiles"], 32, lw=2.8)
    prod = rdkit_fragment(E["product_smiles"], 32, lw=2.8)
    defs = arrow_def("pe-t", TEAL) + arrow_def("pe-a", AMBER)
    s = [
        # 顶栏：原文证据框（真实反应结构）
        rect(6, 6, 312, 114, MINT2, "#B7D9D2", rx=9, sw=1.3),
        rect(14, 13, 86, 22, TEAL, "none", rx=5, sw=0),
        tx(57, 29, "原文证据", 13.5, WHITE, 800, "middle"),
        tx(308, 29, f"DOI {E['doi']}", 13, MUTE, 700, "end", "Arial,sans-serif"),
        # 真实底物 -> 产物
        rect(14, 41, 134, 70, WHITE, "#D6E6E3", rx=6, sw=1.0),
        nest(sub, 16, 43, 130, 66),
        f'<line x1="152" y1="76" x2="170" y2="76" stroke="{TEAL}" stroke-width="2.4" marker-end="url(#pe-t)"/>',
        rect(176, 41, 134, 70, WHITE, "#D6E6E3", rx=6, sw=1.0),
        nest(prod, 178, 43, 130, 66),
        # 向下证据锚定虚线箭头
        f'<line x1="88" y1="120" x2="88" y2="142" stroke="{TEAL}" stroke-width="2.0" stroke-dasharray="4 3" marker-end="url(#pe-t)"/>',
        f'<line x1="236" y1="120" x2="236" y2="142" stroke="{AMBER}" stroke-width="2.0" stroke-dasharray="4 3" marker-end="url(#pe-a)"/>',
        # 中段：结构化字段绑定
        rect(6, 146, 312, 82, WHITE, BORDER, rx=9, sw=1.3),
        tx(16, 166, "字段绑定", 14, TEAL_DK, 800),
        tx(308, 166, "行号锚定 · real_nitrone_001", 12.5, MUTE, 600, "end"),
        # 4 个已验证条件芯片
        rect(14, 174, 68, 22, MINT, "none", rx=5, sw=0),
        tx(48, 189.5, "75 °C", 13.5, TEAL_DK, 800, "middle", "Arial,sans-serif"),
        rect(88, 174, 62, 22, MINT, "none", rx=5, sw=0),
        tx(119, 189.5, "甲苯", 13.5, TEAL_DK, 800, "middle"),
        rect(156, 174, 68, 22, MINT, "none", rx=5, sw=0),
        tx(190, 189.5, "0.1 M", 13.5, TEAL_DK, 800, "middle", "Arial,sans-serif"),
        rect(230, 174, 80, 22, MINT, "none", rx=5, sw=0),
        tx(270, 189.5, "Et₃N / 过夜", 12.5, TEAL_DK, 800, "middle"),
        # 缺失字段标黄门控
        rect(14, 201, 296, 21, AMBER_BG, "#E5BF87", rx=5, sw=1.0),
        tx(162, 216, "⚠ 产率 / dr 原文未报告 · 标黄待复核", 13, AMBER, 800, "middle"),
        # 底部：人工复核闭环条
        f'<line x1="162" y1="228" x2="162" y2="244" stroke="{TEAL}" stroke-width="2.0" marker-end="url(#pe-t)"/>',
        rect(6, 246, 312, 28, TEAL, "none", rx=7, sw=0),
        tx(162, 265, "人工复核确认  ✓  →  推送 RPH-P", 14.5, WHITE, 800, "middle"),
    ]
    return wrap("".join(s), 324, 280, defs)


def svg_P(P):
    """02 RPH-P：真实硝酮竞争反应网络（主通道 + 区域异构竞争 + 副反应分流）"""
    act = P["active_species_smiles"]
    m = Chem.MolFromSmiles(act)
    dip, alk = P["dipole"], P["dipolarophile"]
    hl_a = [dip["O"], dip["N"], dip["Calpha"]] + alk
    hl_c = {dip["O"]: (0.70, 0.36, 0.26), dip["N"]: TE, dip["Calpha"]: TE, alk[0]: BL, alk[1]: BL}
    b1 = m.GetBondBetweenAtoms(dip["N"], dip["Calpha"]).GetIdx()
    b2 = m.GetBondBetweenAtoms(alk[0], alk[1]).GetIdx()
    sub = rdkit_fragment(act, 30, hl_a, hl_c, [b1, b2], {b1: TE, b2: BL}, lw=2.8)
    frags = {}
    for p in P["products"]:
        pm = Chem.MolFromSmiles(p["smiles"])
        ring = next(r for r in pm.GetRingInfo().AtomRings()
                    if len(r) == 5 and {"N", "O"} <= {pm.GetAtomWithIdx(i).GetSymbol() for i in r})
        rb = [b.GetIdx() for b in pm.GetBonds() if b.GetBeginAtomIdx() in ring and b.GetEndAtomIdx() in ring]
        col = TE if p["regio"] == "identity" else PU
        frags[p["regio"]] = rdkit_fragment(p["smiles"], 30, ring, {i: (*col, 0.28) for i in ring}, rb, {b: col for b in rb}, lw=2.8)

    defs = arrow_def("pp-t", TEAL) + arrow_def("pp-p", PURPLE) + arrow_def("pp-b", BROWN)
    s = [
        # 顶栏：生成式建议 -> 确定性守恒校验
        rect(6, 6, 132, 34, "#FFFBF4", AMBER, rx=7, sw=1.3, dash="4 3"),
        tx(72, 28, "电子流候选建议", 13.5, AMBER, 800, "middle"),
        f'<line x1="140" y1="23" x2="158" y2="23" stroke="{TEAL}" stroke-width="2.2" marker-end="url(#pp-t)"/>',
        rect(162, 6, 156, 34, MINT, TEAL, rx=7, sw=1.4),
        tx(240, 28, f"守恒图文法 · {P['n_checks']}/{P['n_checks']} ✓", 13.5, TEAL_DK, 800, "middle"),
        # 复杂底物卡片（真实分子内硝酮-烯烃）
        rect(6, 48, 312, 72, WHITE, BORDER, rx=9, sw=1.3),
        nest(sub, 12, 52, 180, 64),
        tx(198, 72, "复杂底物", 14.5, INK, 800),
        tx(198, 92, "分子内硝酮 [3+2]", 13, TEAL_DK, 700),
        tx(198, 110, "4 核心通道 + 耗散", 12.5, MUTE, 600),
        # 三分叉竞争箭头（严格对准三张底卡正中心：63 / 183 / 282）
        f'<path d="M90,120 V132 H63 V147" stroke="{TEAL}" stroke-width="2.2" marker-end="url(#pp-t)"/>',
        f'<path d="M162,120 V132 H183 V147" stroke="{PURPLE}" stroke-width="2.2" marker-end="url(#pp-p)"/>',
        f'<path d="M234,120 V132 H282 V147" stroke="{BROWN}" stroke-width="2.0" stroke-dasharray="4 3" marker-end="url(#pp-b)"/>',
        # 左卡：主产物 P1 (identity)
        rect(6, 152, 114, 122, WHITE, TEAL, rx=8, sw=1.5),
        rect(6, 152, 114, 24, TEAL, "none", rx=7, sw=0),
        tx(63, 169, "主反应 P1", 13.5, WHITE, 800, "middle"),
        nest(frags["identity"], 10, 180, 106, 66),
        tx(63, 264, "identity · re/si", 12.5, TEAL_DK, 700, "middle", "Arial,sans-serif"),
        # 中卡：区域异构竞争 P2 (swapped)
        rect(126, 152, 114, 122, WHITE, PURPLE, rx=8, sw=1.4),
        rect(126, 152, 114, 24, PURPLE_BG, "none", rx=7, sw=0),
        tx(183, 169, "区域异构 P2", 13.5, PURPLE, 800, "middle"),
        nest(frags["swapped"], 130, 180, 106, 66),
        tx(183, 264, "swapped · re/si", 12.5, PURPLE, 700, "middle", "Arial,sans-serif"),
        # 右卡：副反应 / 失活耗散通道
        rect(246, 152, 72, 122, BROWN_BG, BROWN, rx=8, sw=1.3, dash="4 3"),
        tx(282, 175, "副反应", 13.5, BROWN, 800, "middle"),
        tx(282, 195, "与失活", 13.5, BROWN, 800, "middle"),
        ln(256, 206, 308, 206, "#DCB6A6", 1.1),
        tx(282, 226, "水解", 13, "#6E3A28", 700, "middle"),
        tx(282, 246, "降解", 13, "#6E3A28", 700, "middle"),
        tx(282, 265, "逆过程", 12.5, "#6E3A28", 700, "middle"),
    ]
    return wrap("".join(s), 324, 280, defs)


def svg_C(C):
    """03 RPH-C：四级多保真计算漏斗 + 右侧失败分支归档（真实批次统计）"""
    defs = arrow_def("pc-t", TEAL_DK) + arrow_def("pc-b", BROWN)
    # 左侧漏斗（x: 6..218），右侧失败留存归档柱（x: 238..318）
    stages = [
        ("L4 构象系综", "ETKDGv3 / GFN-FF", "#0E625B", 0),
        ("L3 路径搜索", "GSM · GFN2-xTB", "#147E75", 10),
        ("DFT 优化与频率", "B97-3c · 双向 IRC", "#24998F", 20),
        ("高精度单点能", "ωB97M-V / L1 锚点", "#42B2A7", 30),
    ]
    s = []
    y = 10
    cx = 112
    for i, (title, sub, col, inset) in enumerate(stages):
        xl1, xr1 = 6 + inset, 218 - inset
        xl2, xr2 = xl1 + 8, xr1 - 8
        pts = f"{xl1},{y} {xr1},{y} {xr2},{y + 52} {xl2},{y + 52}"
        s.append(f'<polygon points="{pts}" fill="{col}"/>')
        s.append(tx(cx, y + 23, title, 15.5, WHITE, 800, "middle"))
        s.append(tx(cx, y + 43, sub, 12.5, "#E0F5F2", 700, "middle"))
        if i < 3:
            s.append(f'<line x1="{cx}" y1="{y + 53}" x2="{cx}" y2="{y + 66}" stroke="{TEAL_DK}" stroke-width="2.0" marker-end="url(#pc-t)"/>')
            # 失败分支水平虚线箭头连向右侧归档箱
            ym = y + 26
            s.append(f'<line x1="{xr1 - 3}" y1="{ym}" x2="234" y2="{ym}" stroke="{BROWN}" stroke-width="1.7" stroke-dasharray="4 3" marker-end="url(#pc-b)"/>')
        y += 69

    # 右侧：失败样本留存归档竖框
    s += [
        rect(238, 10, 80, 260, BROWN_BG, BROWN, rx=9, sw=1.4, dash="5 3"),
        rect(244, 18, 68, 42, BROWN, "none", rx=6, sw=0),
        tx(278, 36, "失败分支", 13.5, WHITE, 800, "middle"),
        tx(278, 53, "完整归档", 13.5, WHITE, 800, "middle"),
        # 真实批次资产口径
        tx(278, 84, "[3+2] 批次", 12.5, "#6E3A28", 700, "middle"),
        tx(278, 103, f"{C['qc_asset_total']} 项资产", 13.5, INK, 800, "middle"),
        rect(246, 114, 64, 28, MINT, "none", rx=5, sw=0),
        tx(278, 133, f"{C['done']} 完成", 13.5, TEAL_DK, 800, "middle"),
        rect(246, 148, 64, 28, WHITE, "#DCA894", rx=5, sw=1.1),
        tx(278, 167, f"{C['failed']} 失败", 13.5, BROWN, 800, "middle"),
        rect(246, 182, 64, 28, AMBER_BG, "#E4BE86", rx=5, sw=1.1),
        tx(278, 201, f"{C['superseded']} 取代", 13.5, AMBER, 800, "middle"),
        ln(248, 222, 308, 222, "#DFB8A8", 1.1),
        tx(278, 241, "保留证据", 13, "#6E3A28", 800, "middle"),
        tx(278, 259, "辅助诊断", 13, "#6E3A28", 700, "middle"),
    ]
    return wrap("".join(s), 324, 280, defs)


def svg_F(F):
    """04 RPH-F：基于 row_003 真实 L2 数据（ωB97M-V//B97-3c）的 R → TS → P 动态演化图"""
    R, TS, P = F["R"], F["TS"], F["P"]
    # 上半部分（y: 26..128）：反应能量剖面（真实能量线性映射，TS 与 P 标签留足净空）
    ey = lambda e: 82.0 - e * 1.25
    xr, xt, xp = 128, 202, 276
    yr, yt, yp = ey(R["rel_E_kcal"]), ey(TS["rel_E_kcal"]), ey(P["rel_E_kcal"])

    s = [
        # 顶栏标签
        tx(8, 19, "实测路径 · row_003", 13.5, INK, 800),
        tx(316, 19, "ωB97M-V // B97-3c", 12.5, MUTE, 700, "end", "Arial,sans-serif"),
        # 能量坐标框
        rect(6, 26, 312, 102, MINT2, "#C8E0DA", rx=8, sw=1.1),
        # 纵向对齐参考线贯穿到下方演化条
        ln(xr, 30, xr, 266, "#D3E3E0", 1.1, "3 3"),
        ln(xt, 30, xt, 266, "#D3E3E0", 1.1, "3 3"),
        ln(xp, 30, xp, 266, "#D3E3E0", 1.1, "3 3"),
        # 参考零线
        ln(18, yr, 312, yr, "#B8CECA", 1.0, "4 3"),
        # 左侧纵轴文字
        tx(14, 52, "ΔE", 13, MUTE, 800, "start", "Arial,sans-serif"),
        tx(14, 67, "(kcal/", 11.5, MUTE, 600, "start", "Arial,sans-serif"),
        tx(14, 80, "mol)", 11.5, MUTE, 600, "start", "Arial,sans-serif"),
        # 反应势能曲线 R -> TS -> P
        f'<path d="M82,{yr:.1f} H{xr} C{xr + 26},{yr:.1f} {xt - 26},{yt:.1f} {xt},{yt:.1f} '
        f'C{xt + 26},{yt:.1f} {xp - 26},{yp:.1f} {xp},{yp:.1f} H312" stroke="{TEAL}" stroke-width="3.0" stroke-linecap="round"/>',
        # 三态节点圆与实测能量标注（均留足 10+ px 净空）
        f'<circle cx="{xr}" cy="{yr:.1f}" r="5" fill="{WHITE}" stroke="{TEAL_DK}" stroke-width="2.5"/>',
        tx(xr, yr - 11, "R · 0.0", 13.5, INK, 800, "middle"),
        f'<circle cx="{xt}" cy="{yt:.1f}" r="5.5" fill="{BROWN}" stroke="{WHITE}" stroke-width="1.8"/>',
        tx(xt, yt - 11, f"TS · +{TS['rel_E_kcal']:.1f}", 13.5, BROWN, 800, "middle"),
        f'<circle cx="{xp}" cy="{yp:.1f}" r="5" fill="{TEAL}" stroke="{WHITE}" stroke-width="1.8"/>',
        tx(xp + 6, yp - 14, f"P −{abs(P['rel_E_kcal']):.1f}", 13, TEAL_DK, 800, "middle"),
        # 左下说明多步体系含中间体 I
        tx(14, 121, "多步反应同步含中间体 I", 12, MUTE, 600),
    ]

    # 下半部分（y: 136..274）：三行直观物理描述符演化条（几何距 / Mayer 键级 / Mulliken 电荷）
    s.append(rect(6, 134, 312, 140, WHITE, BORDER, rx=8, sw=1.2))
    metrics = [
        ("成键距", "d(O···C) Å", [R["d_OC_A"], TS["d_OC_A"], P["d_OC_A"]],
         [f"{R['d_OC_A']:.2f}", f"{TS['d_OC_A']:.2f}", f"{P['d_OC_A']:.2f}"], 4.2, "#1D4ED8"),
        ("键级", "Mayer BO", [0.0, TS["mayer_OC"], P["mayer_OC"]],
         ["0.00", f"{TS['mayer_OC']:.2f}", f"{P['mayer_OC']:.2f}"], 1.1, TEAL),
        ("电荷", "q(O) Mulliken", [abs(R["q_O"]), abs(TS["q_O"]), abs(P["q_O"])],
         [f"−{abs(R['q_O']):.2f}", f"−{abs(TS['q_O']):.2f}", f"−{abs(P['q_O']):.2f}"], 0.65, BROWN),
    ]
    yy = 144
    for idx, (cn, sub, vals, labs, vmax, col) in enumerate(metrics):
        if idx > 0:
            s.append(ln(12, yy - 6, 312, yy - 6, "#E7F0EE", 1.0))
        s.append(tx(14, yy + 13, cn, 14, INK, 800))
        s.append(tx(14, yy + 30, sub, 11.5, MUTE, 600, "start", "Arial,sans-serif"))
        # 三个竖向节点对应迷你演化柱（居中在 xr, xt, xp）
        for cx, v, lb in zip((xr, xt, xp), vals, labs):
            bw = max(4, round(54 * min(v / vmax, 1.0)))
            s.append(f'<rect x="{cx - 27}" y="{yy + 21}" width="54" height="9" rx="4.5" fill="#EDF4F2"/>')
            if v > 0.01:
                s.append(f'<rect x="{cx - 27}" y="{yy + 21}" width="{bw}" height="9" rx="4.5" fill="{col}"/>')
            s.append(tx(cx, yy + 14, lb, 13.5, INK, 800, "middle", "Arial,sans-serif"))
        yy += 44
    return wrap("".join(s), 324, 280)


def svg_M(M):
    """05 RPH-M：物理基线 + ML 残差融合进入竞争网络，输出产率预测与限产归因"""
    defs = arrow_def("pm-t", TEAL_DK) + arrow_def("pm-a", AMBER) + arrow_def("pm-b", BROWN)
    s = [
        # 顶栏核心方程卡
        rect(6, 6, 312, 50, MINT, TEAL, rx=9, sw=1.5),
        (f'<text x="162" y="39" font-size="22" font-weight="700" fill="{INK}" text-anchor="middle" '
         f'font-family="{MATH}" font-style="italic">'
         f'log k<tspan font-size="14" dy="5">i</tspan><tspan dy="-5"> = log k</tspan><tspan font-size="14" dy="5">i</tspan>'
         f'<tspan font-size="12" dy="-11" font-style="normal">phys</tspan><tspan dy="6"> + f</tspan><tspan font-size="14" dy="5">θ</tspan>'
         f'<tspan dy="-5">(x</tspan><tspan font-size="14" dy="5">i</tspan><tspan dy="-5">)</tspan></text>'),
        # 双源并行卡：物理基线 + ML 残差
        rect(6, 70, 140, 58, WHITE, TEAL, rx=8, sw=1.5),
        tx(76, 94, "物理基线", 15.5, TEAL_DK, 800, "middle"),
        tx(76, 116, "TST · ΔG‡ᵢ", 13.5, MUTE, 700, "middle"),
        tx(162, 106, "＋", 22, TEAL_DK, 800, "middle"),
        rect(178, 70, 140, 58, "#FFFBF5", AMBER, rx=8, sw=1.5, dash="5 3"),
        tx(248, 94, "ML 残差校正", 15.5, AMBER, 800, "middle"),
        (f'<text x="248" y="116" font-size="13.5" font-weight="700" fill="{MUTE}" text-anchor="middle" font-family="{FONT}">'
         f'未知偏差 <tspan font-family="{MATH}" font-style="italic">f</tspan><tspan dx="1.8" font-size="10" dy="3">θ</tspan>'
         f'<tspan dx="0.8" dy="-3" font-family="{MATH}" font-style="italic">(x</tspan><tspan dx="0.8" font-size="10" dy="3">i</tspan>'
         f'<tspan dy="-3" font-family="{MATH}" font-style="italic">)</tspan></text>'),
        # 汇聚进入竞争网络动力学
        f'<path d="M76,128 V142 H148 V152" stroke="{TEAL_DK}" stroke-width="2.0" marker-end="url(#pm-t)"/>',
        f'<path d="M248,128 V142 H176 V152" stroke="{AMBER}" stroke-width="2.0" marker-end="url(#pm-a)"/>',
        # 竞争网络动力学核
        rect(6, 156, 312, 68, MINT2, TEAL, rx=9, sw=1.4),
        tx(162, 178, "竞争网络动力学传播", 15, INK, 800, "middle"),
        # 3 支竞争通道速率示意标签
        rect(16, 188, 86, 26, TEAL, "none", rx=6, sw=0),
        tx(59, 206, "k₁ 主路径", 13, WHITE, 800, "middle"),
        rect(112, 188, 96, 26, WHITE, PURPLE, rx=6, sw=1.2),
        tx(160, 206, "k₂ 异构竞争", 13, PURPLE, 800, "middle"),
        rect(218, 188, 90, 26, BROWN_BG, BROWN, rx=6, sw=1.1, dash="3 2"),
        (f'<text x="263" y="206" font-size="13" font-weight="800" fill="{BROWN}" text-anchor="middle" font-family="{FONT}">'
         f'k<tspan font-size="9.5" dy="3">loss</tspan><tspan dy="-3"> 损耗</tspan></text>'),
        # 输出箭头
        f'<line x1="92" y1="224" x2="92" y2="241" stroke="{TEAL_DK}" stroke-width="2.2" marker-end="url(#pm-t)"/>',
        f'<line x1="232" y1="224" x2="232" y2="241" stroke="{BROWN}" stroke-width="2.2" marker-end="url(#pm-b)"/>',
        # 底部双输出胶囊
        rect(6, 245, 148, 30, TEAL, "none", rx=8, sw=0),
        tx(80, 265, "产率与选择性预测", 14.5, WHITE, 800, "middle"),
        rect(170, 245, 148, 30, BROWN, "none", rx=8, sw=0),
        tx(244, 265, "限产机理定量归因", 14.5, WHITE, 800, "middle"),
    ]
    return wrap("".join(s), 324, 280, defs)


def main():
    literature_figures()
    svgs = {
        "lit05": svg_lit05(),
        "e": svg_E(DATA["E"]),
        "p": svg_P(DATA["P"]),
        "c": svg_C(DATA["C"]),
        "f": svg_F(DATA["F"]),
        "m": svg_M(DATA["M"]),
    }
    (LIT / "p7v2_svgs.json").write_text(json.dumps(svgs, ensure_ascii=False), encoding="utf-8")
    for k, v in svgs.items():
        m = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', v)
        print(f"svg {k}: viewBox {m.group(1)}x{m.group(2)}, {len(v)} chars")

    b64 = lambda n: base64.b64encode((LIT / n).read_bytes()).decode()
    cards = ""
    for n in ["p7v2_lit01_openchemie_fig1.png", "p7v2_lit02_flower_fig1b.png",
              "p7v2_lit03_stuyver_fig1bd.png", "p7v2_lit04_sigman_fig1.png"]:
        cards += f'<div class="c top"><div class="box"><img src="data:image/png;base64,{b64(n)}"></div></div>'
    cards += f'<div class="c top"><div class="box">{svgs["lit05"]}</div></div>'
    for k in "epcfm":
        cards += f'<div class="c bot"><div class="box">{svgs[k]}</div></div>'
    html = (
        '<!doctype html><meta charset="utf-8"><style>'
        'body{margin:0;padding:16px;background:#F5F8F7;font-family:"Microsoft YaHei",sans-serif}'
        '.g{display:grid;grid-template-columns:repeat(5,346px);gap:16px;width:1794px}'
        '.c{border:1px solid #CBDDD9;border-radius:12px;background:#fff;padding:8px;box-sizing:border-box}'
        '.c.top{height:208px}.c.bot{height:300px;background:#E3F2EE}'
        '.box{width:100%;height:100%;background:#fff;border-radius:8px;display:flex;align-items:center;justify-content:center;overflow:hidden}'
        '.box img{max-width:100%;max-height:100%;object-fit:contain}.box svg{width:100%;height:100%;display:block}'
        '</style><div class="g">' + cards + '</div>'
    )
    out = Path(os.environ.get("TEMP", ".")) / "p7_figs" / "p7v2_preview.html"
    out.write_text(html, encoding="utf-8")
    print("preview:", out)


if __name__ == "__main__":
    main()
