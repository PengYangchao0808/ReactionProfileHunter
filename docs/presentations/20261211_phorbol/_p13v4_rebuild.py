# -*- coding: utf-8 -*-
"""P13 v4：把科学叙事改为“局部规律已经显现，跨体系泛化是下一阶段的科学问题”。

下层改为 44 : 26 : 30 三栏：
  左  初步选择性规律——dr campaign 24 条真实记录的 ΔΔE_rxn → ΔΔE‡ 散点（test / train 按 split 标签着色）
      + 组内去重 R² 等核心统计；回归线为组内 19 条线性回归；
  中  实验产率的多维物理信号——6 项特征的 Spearman ρ 横向条形图（数值取自用户消息中的热图摘录，n = 21）；
  右 高质量结构化数据空间——578 / 93 / 50、两类数据来源、复杂中环稀缺倒金字塔与既有 Phorbol 骨架。

数据口径（务必如实讲）：
  * 左栏 24 条记录逐字录入自用户 2026-12-13 粘贴的 dr campaign 最终报告结果表，存于
    assets/literature/p13v4_dr_campaign.json；所有统计量由本脚本用 numpy 重算，并与报告值逐项核对一致（断言）。
  * 来源字段核查：数据表“文章来源”列只有 row_034 / row_035 填了 DOI，其余 campaign 行为空，
    row_075 / 076 / 077 / 079 不在本地表里；“test = 课题组内部、train = 外部文献”仍是暂定对应，图上按 split 标签着色。
  * 中栏 6 个 ρ 未能核对特征定义（没有热图原文件），只是照录用户给出的数值。
  * 右栏 578 / 93 / 50 沿用 SOURCES_P13.md §1 的真实清单统计；Phorbol 前体结构仍缺失（不绘制）。
仅替换 index2.html 中 P13 专属 CSS 块与 <section id="p13"> 块。
用法：python _p13v4_rebuild.py [左栏图宽 中栏图宽 右栏图宽 左栏图高 中栏图高 右栏图高]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
LIT = HERE / "assets" / "literature"
SVGS = json.loads((LIT / "p13v3_svgs.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(HERE))
import _p13v3_figs as v3  # 复用既有 Phorbol 骨架高亮函数（不改科学内容）

# ---------------------------------------------------------------- dr campaign 最终报告结果表（用户 2026-12-13 粘贴，逐字录入）
# row, split, dr ΔE‡, main L3 ΔE‡, ΔΔE‡, dr ΔE_rxn, main ΔE_rxn, ΔΔE_rxn   （kcal/mol，r2SCAN-3c 气相）
DR_TABLE = """
row_013 train 25.98 31.03 -5.05 -12.35 -13.71 1.36
row_034 train 31.39 22.88 8.50 -13.08 -9.26 -3.82
row_035 train 28.11 30.22 -2.11 -10.60 -13.91 3.30
row_039 train 23.35 30.90 -7.55 -18.48 -24.87 6.39
row_051 train 52.76 38.13 14.63 3.49 -17.80 21.29
row_054 test 12.95 15.61 -2.66 -23.34 -17.71 -5.63
row_055 test 12.95 15.61 -2.66 -23.34 -17.71 -5.63
row_056 test 12.95 15.61 -2.66 -23.34 -17.65 -5.69
row_060 test 12.79 15.51 -2.72 -23.17 -17.79 -5.38
row_061 test 12.79 15.51 -2.72 -23.17 -17.79 -5.38
row_062 test 15.15 16.45 -1.30 -20.71 -15.87 -4.84
row_064 test 14.16 13.86 0.30 -24.06 -22.65 -1.41
row_066 test 17.70 17.06 0.64 -19.35 -19.12 -0.23
row_067 test 14.16 13.32 0.83 -22.17 -21.39 -0.79
row_068 test 12.01 12.47 -0.46 -25.51 -23.26 -2.25
row_069 test 10.67 12.52 -1.85 -25.82 -21.87 -3.95
row_071 test 15.29 17.35 -2.06 -22.53 -19.12 -3.41
row_072 test 19.80 16.33 3.47 -17.08 -18.98 1.90
row_073 test 14.09 9.83 4.26 -23.31 -24.15 0.84
row_074 test 18.80 15.74 3.06 -14.35 -16.29 1.94
row_075 test 21.71 11.61 10.09 -10.97 -20.22 9.25
row_076 test 21.43 9.95 11.49 -12.18 -22.15 9.98
row_077 test 14.01 14.31 -0.30 -21.11 -19.61 -1.49
row_079 test 26.89 14.13 12.76 -10.59 -18.93 8.34
"""
DUP = {"row_055", "row_056", "row_061"}                                                  # 同结构重复记录
STEREO7 = {"row_013", "row_054", "row_055", "row_056", "row_060", "row_061", "row_062"}  # 主产物立体未被 RPH-P 精确复现
SUSPECT = "row_051"                                                                     # dr 鞍点可疑


def _rank(a):
    a = np.asarray(a, float)
    order = np.argsort(a, kind="mergesort")
    ranks = np.empty(len(a))
    sa = a[order]
    i = 0
    while i < len(a):
        j = i
        while j + 1 < len(a) and sa[j + 1] == sa[i]:
            j += 1
        ranks[order[i:j + 1]] = 0.5 * (i + j) + 1
        i = j + 1
    return ranks


def _stats(rs):
    x = np.array([r["ddx"] for r in rs])
    y = np.array([r["dd"] for r in rs])
    slope, inter = np.polyfit(x, y, 1)
    yhat = slope * x + inter
    return dict(n=len(rs), r=float(np.corrcoef(x, y)[0, 1]), rho=float(np.corrcoef(_rank(x), _rank(y))[0, 1]),
                R2=float(1 - ((y - yhat) ** 2).sum() / ((y - y.mean()) ** 2).sum()), slope=float(slope), inter=float(inter))


DR = []
for _ln in DR_TABLE.strip().splitlines():
    _p = _ln.split()
    DR.append(dict(row=_p[0], split=_p[1], dr=float(_p[2]), main=float(_p[3]), dd=float(_p[4]), drx=float(_p[5]), mainx=float(_p[6]), ddx=float(_p[7])))
assert len(DR) == 24 and sum(r["split"] == "train" for r in DR) == 5
for _r in DR:                                   # 表内算术自洽：ΔΔE = dr − main
    assert abs((_r["dr"] - _r["main"]) - _r["dd"]) < 0.011 + 1e-9, _r["row"]
    assert abs((_r["drx"] - _r["mainx"]) - _r["ddx"]) < 0.011 + 1e-9, _r["row"]

ST = {
    "test19": _stats([r for r in DR if r["split"] == "test"]),
    "test16": _stats([r for r in DR if r["split"] == "test" and r["row"] not in DUP]),
    "test13": _stats([r for r in DR if r["split"] == "test" and r["row"] not in STEREO7]),
    "train5": _stats([r for r in DR if r["split"] == "train"]),
    "train4": _stats([r for r in DR if r["split"] == "train" and r["row"] != SUSPECT]),
    "all24": _stats(DR),
}
# 与用户 2026-12-13 报告的统计量逐项核对（容差 6e-4；唯一出入：train4 的 R² 重算为 0.8425，
# 报告写 0.843，属第三位小数的舍入差，该值不上页面）
_CLAIM = {"test19": (0.980, 0.951, 0.960, 0.955, 2.143), "test16": (0.978, 0.962, 0.957), "test13": (0.980, 0.951, 0.961),
          "train5": (0.471, 0.100, 0.221), "train4": (-0.918, -0.800, 0.843), "all24": (0.697, 0.585, 0.485)}
for _k, _c in _CLAIM.items():
    _s = ST[_k]
    _got = (_s["r"], _s["rho"], _s["R2"]) + ((_s["slope"], _s["inter"]) if len(_c) == 5 else ())
    assert all(abs(g - c) < 6e-4 for g, c in zip(_got, _c)), (_k, _got, _c)
(LIT / "p13v4_dr_campaign.json").write_text(json.dumps({
    "provenance": "用户 2026-12-13 粘贴的 dr campaign 最终报告结果表（24/24 完成；row_035 main L3 已于 2026-12-13 重跑）；kcal/mol，r2SCAN-3c 气相；"
                  "统计量由 _p13v4_rebuild.py 用 numpy 重算，并与报告值逐项核对一致（容差 6e-4；train4 的 R² 重算 0.8425，报告写 0.843，为舍入差，不上页面）",
    "source_field_check": "40_data/datasets/(3+2)数据收集-1.xlsx 的“文章来源”列：仅 row_034 (10.1021/acs.orglett.0c00905)、row_035 (10.1016/j.tet.2020.131913) 有 DOI；"
                          "row_013/039/051、054–074 为空；row_075/076/077/079 不在本地表内",
    "rows": DR, "duplicates": sorted(DUP), "stereo_not_reproduced": sorted(STEREO7), "suspect_saddle": SUSPECT, "stats": ST},
    ensure_ascii=False, indent=1), encoding="utf-8")

R2_IN16 = ST["test16"]["R2"]
YIELD = [  # (特征名称（用户原文简写）, Spearman ρ) —— 取自用户消息中的产率热图摘录，n = 21（未能核对定义）
    ("构象窗口平均能量差", 0.57),
    ("TS 虚频", 0.51),
    ("反应中心平均夹角", 0.47),
    ("TS 成键距离", -0.45),
    ("反应能", -0.43),
    ("活化能垒", -0.38),
]
GREEN, GREEN_BG, GREEN_BD = "#15803D", "#EAF6EE", "#B8DEC5"
ORANGE, ORANGE_BG, ORANGE_BD = "#D97706", "#FDF1DF", "#F0C894"
PURPLE, GRAY = "#6D28D9", "#64748B"
INK, MUTE, TEAL_DK = "#142F39", "#54707A", "#07625B"
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"
NUM = "Arial,'Segoe UI',sans-serif"

HW = [int(x) for x in sys.argv[1:4]] or [731, 418, 488]
HH = [int(x) for x in sys.argv[4:7]] or [274, 274, 214]


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def t(x, y, s, size=20, fill=INK, weight=700, anchor="start", family=None):
    f = f' font-family="{family}"' if family else ""
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}"{f}>{esc(s)}</text>'


def rect(x, y, w, h, fill="#fff", stroke="none", rx=8, sw=1.5):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'


def ln(x1, y1, x2, y2, stroke=INK, sw=1.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{d}/>'


def wrap(inner, w, h, defs=""):
    d = f"<defs>{defs}</defs>" if defs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" fill="none" font-family="{FONT}" aria-hidden="true">{d}{inner}</svg>'


def head(mid, color):
    return (f'<marker id="{mid}" markerWidth="12" markerHeight="12" refX="9" refY="6" orient="auto" markerUnits="userSpaceOnUse">'
            f'<path d="M1 1.5L11 6L1 10.5Z" fill="{color}"/></marker>')


# ====================================================================== 左栏：真实散点（ΔΔE_rxn → ΔΔE‡，24 条）
def fig_select():
    W, H = HW[0], HH[0]
    X0, X1, Y0, Y1 = 58, W - 15, 20, H - 45          # 绘图区像素范围
    XD, YD = (-8.0, 23.0), (-10.0, 17.0)              # 数据范围（kcal/mol）
    X = lambda v: X0 + (v - XD[0]) * (X1 - X0) / (XD[1] - XD[0])
    Y = lambda v: Y1 - (v - YD[0]) * (Y1 - Y0) / (YD[1] - YD[0])
    s = []
    for v in (-5, 0, 5, 10, 15, 20):
        s.append(ln(X(v), Y0, X(v), Y1, "#9DB3B8" if v == 0 else "#D5DEE3", 1.3 if v == 0 else 1))
        s.append(t(X(v), Y1 + 20, str(v).replace("-", "−"), 15, MUTE, 700, "middle", NUM))
    for v in (-5, 0, 5, 10, 15):
        s.append(ln(X0, Y(v), X1, Y(v), "#9DB3B8" if v == 0 else "#D5DEE3", 1.3 if v == 0 else 1))
        s.append(t(X0 - 8, Y(v) + 5, str(v).replace("-", "−"), 15, MUTE, 700, "end", NUM))
    s.append(ln(X0, Y1, X1, Y1, "#9DB3B8", 1.6) + ln(X0, Y0, X0, Y1, "#9DB3B8", 1.6))
    s.append(t((X0 + X1) / 2, Y1 + 40, "ΔΔE_rxn（kcal/mol）[dr − main]", 16, INK, 750, "middle"))
    s.append(f'<text x="16" y="{(Y0 + Y1) / 2:.1f}" font-size="16" fill="{INK}" font-weight="750" text-anchor="middle" '
             f'transform="rotate(-90 16 {(Y0 + Y1) / 2:.1f})">ΔΔE‡（kcal/mol）[dr − main]</text>')
    # 组内 19 条线性回归线（斜率 0.955、截距 2.143，由表重算）
    a, b = ST["test19"]["slope"], ST["test19"]["inter"]
    s.append(ln(X(-8), Y(a * -8 + b), X(15.5), Y(a * 15.5 + b), GREEN, 2.2, "8 5"))
    # 数据点：test 绿、train 橙；重复记录加空心外圈；row_051 加紫色环
    for r in DR:
        if r["row"] == SUSPECT:
            s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="11.5" fill="none" stroke="{PURPLE}" stroke-width="3"/>')
        s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="6.5" fill="{GREEN if r["split"] == "test" else ORANGE}" stroke="#fff" stroke-width="1.4"/>')
    for r in DR:
        if r["row"] in DUP:
            s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="9.5" fill="none" stroke="{GREEN}" stroke-width="1.8"/>')
    s.append(t(X(DR[4]["ddx"]) - 16, Y(DR[4]["dd"]) + 26, "row_051 可疑鞍点", 15, PURPLE, 800, "end"))
    # 图例（左上空白区）
    s.append(f'<circle cx="70" cy="35" r="6.5" fill="{GREEN}"/>' + t(84, 40, "test（19）", 16, INK, 700))
    s.append(f'<circle cx="196" cy="35" r="6.5" fill="{ORANGE}"/>' + t(210, 40, "train（5）", 16, INK, 700))
    s.append(f'<circle cx="70" cy="60" r="7.5" fill="none" stroke="{GREEN}" stroke-width="1.8"/>' + t(84, 65, "重复记录", 16, INK, 700))
    s.append(f'<circle cx="196" cy="60" r="8" fill="none" stroke="{PURPLE}" stroke-width="2.6"/>' + t(210, 65, "可疑鞍点", 16, INK, 700))
    # 核心统计（右下空白区）
    bx, by = 386, Y1 - 96
    s.append(rect(bx, by, X1 - bx, 88, "#FFFFFF", "#D5DEE3", 9, 1.2))
    s.append(t(bx + 12, by + 32, f"R² {R2_IN16:.3f}", 32, GREEN, 800, "start", NUM))
    s.append(t(bx + 176, by + 30, f"r {ST['test16']['r']:.3f} · ρ {ST['test16']['rho']:.3f}", 16, GREEN, 800, "start", NUM))
    s.append(t(bx + 12, by + 60, f"组内去重 n=16 · 回归 {a:.3f}x+{b:.3f}（n=19）", 15, "#334155", 700))
    s.append(t(bx + 12, by + 80, f"外部文献 n = 5：ρ {ST['train5']['rho']:.3f} · r {ST['train5']['r']:.3f}", 16, ORANGE, 800))
    return wrap("".join(s), W, H)


# ====================================================================== 中栏：实验产率的 Spearman ρ（n = 21）
def fig_yield():
    W, H = HW[1], HH[1]
    x0, sc = 150, 270
    s = [t(0, 22, "与实验产率的 Spearman ρ（n = 21）", 22, INK, 800)]
    for v in (-0.4, -0.2, 0, 0.2, 0.4, 0.6):
        x = x0 + sc * v
        s.append(ln(x, 48, x, 240, "#D5DEE3" if v else "#9DB3B8", 1))
        s.append(t(x, 44, ("−" if v < 0 else ("+" if v else "")) + f"{abs(v):.1f}", 16, MUTE, 700, "middle", NUM))
    y = 54
    for name, rho in YIELD:
        col = GREEN if rho > 0 else ORANGE
        s.append(t(0, y + 17, name, 22, INK, 750))
        s.append(t(W - 2, y + 17, f"{rho:+.2f}".replace("-", "−"), 22, col, 800, "end", NUM))
        a, b = x0 + sc * min(rho, 0), x0 + sc * max(rho, 0)
        s.append(f'<rect x="{a:.1f}" y="{y + 23}" width="{max(b - a, 2):.1f}" height="8" rx="4" fill="{col}"/>')
        y += 33
    return wrap("".join(s), W, H)


# ====================================================================== 右栏：两类数据来源 → 稀缺环系与攻坚目标
def fig_space():
    W, H = HW[2], HH[2]
    ph, vb = v3.phorbol_highlighted()
    defs = head("p13v4-p", PURPLE) + head("p13v4-g", MUTE)
    s = [rect(0, 0, 238, 32, GREEN_BG, GREEN_BD, 8, 1.4), t(119, 22, "课题组实验｜机制深度", 19, GREEN, 800, "middle"),
         rect(250, 0, 238, 32, ORANGE_BG, ORANGE_BD, 8, 1.4), t(369, 22, "外部文献实验｜化学广度", 19, ORANGE, 800, "middle")]
    for x in (119, 369):
        s.append(ln(x, 34, x, 40, MUTE, 1.6).replace("/>", ' marker-end="url(#p13v4-g)"/>'))
    tiers = [("分子间 [3+2]", "丰富", 270, "#DFF1EC", "#075C54"),
             ("5–6 元并环", "较多", 226, "#E3ECF6", "#1D4ED8"),
             ("7–11 元中环", "稀缺", 186, PURPLE, "#FFFFFF")]
    y = 52
    for name, note, w, bg, fg in tiers:
        x = 135 - w / 2
        s.append(f'<polygon points="{x:.1f},{y} {x + w:.1f},{y} {x + w - 9:.1f},{y + 36} {x + 9:.1f},{y + 36}" fill="{bg}"/>')
        s.append(f'<text x="135" y="{y + 24}" text-anchor="middle" fill="{fg}"><tspan font-size="19" font-weight="800">{esc(name)}</tspan>'
                 f'<tspan dx="9" font-size="15" font-weight="700">{esc(note)}</tspan></text>')
        y += 44
    s.append(t(135, 204, "定性示意 · 非数量比例", 16, "#A35D43", 800, "middle"))
    s.append(ln(276, 112, 286, 112, PURPLE, 2.2, "5 4").replace("/>", ' marker-end="url(#p13v4-p)"/>'))
    s.append(v3.nest((ph, 720, 560), 292, 38, 196, 148).replace('viewBox="0 0 720 560"', f'viewBox="{vb}"'))
    s.append(t(390, 204, "Phorbol · 关键环化目标", 16, PURPLE, 800, "middle"))
    return wrap("".join(s), W, H, defs)


# ====================================================================== 上层四卡（沿用 v3 真实科研图）
CARDS = [
    ("a", "01", "阐释反应规律", "profiles", "提炼可迁移的物理规律"),
    ("b", "02", "拓展化学空间", "space", "设计文献未报道的候选反应"),
    ("c", "03", "预测反应可行性", "parity", "预测可行性、产率与选择性"),
    ("d", "04", "实验验证闭环", "loop", "真实合成验证与模型校准"),
]
cards = "\n".join(
    f'      <div class="p13v-sc {cls}"><div class="p13v-hd"><span class="n">{num}</span><h3>{title}</h3></div>'
    f'<div class="p13v-fig">{SVGS[fig]}</div><p class="p13v-ccap">{cap}</p></div>'
    for cls, num, title, fig, cap in CARDS)

CSS = """/* ---- P13 · 论文科学主线：局部规律 → 数据空间 → 跨体系泛化（上层四科学目标 + 下层 44:26:30 三栏 + 底部结论） ---- */
#p13 {padding:28px 76px 20px;gap:12px}
.p13v-h1 {font-size:56px !important;line-height:1.16 !important;margin:2px 0 0 !important}
.p13v-sub {margin:4px 0 0;font-size:26px;color:var(--sub);line-height:1.36;font-weight:500}
.p13v {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}
.p13v-stage {flex:none;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));column-gap:18px}
.p13v-sc {position:relative;display:flex;flex-direction:column;min-width:0;background:#fff;border:1px solid var(--line);border-top:5px solid var(--c);border-radius:14px;padding:8px 12px}
.p13v-sc.a {--c:#2563eb}.p13v-sc.b {--c:#0f766e}.p13v-sc.c {--c:#3b5fa3}.p13v-sc.d {--c:#d97706}
.p13v-sc + .p13v-sc::before {content:"";position:absolute;left:-15px;top:50%;width:11px;height:2.6px;background:var(--teal-ink)}
.p13v-sc + .p13v-sc::after {content:"";position:absolute;left:-6px;top:50%;transform:translateY(-50%);border-left:8px solid var(--teal-ink);border-top:5.5px solid transparent;border-bottom:5.5px solid transparent}
.p13v-hd {flex:none;display:flex;align-items:center;gap:10px;height:40px}
.p13v-hd .n {flex:none;font:800 18px/1 Arial,sans-serif;color:#fff;background:var(--c);padding:6px 9px;border-radius:7px;letter-spacing:.04em}
.p13v-hd h3 {font-size:31px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p13v-stage .p13v-fig {flex:none;height:210px;margin:8px 0 6px;background:#FBFDFD;border:1px solid #E3ECEE;border-radius:9px;overflow:hidden}
.p13v-stage .p13v-fig svg {display:block;width:100%;height:100%}
.p13v-ccap {flex:none;margin:0;font-size:25px;font-weight:750;color:#1F2937;line-height:1.3;text-align:center;white-space:nowrap}
.p13v-fb {flex:none;position:relative;height:28px;margin:-2px 0}
.p13v-fb i {position:absolute;display:block}
.p13v-fb .ln {left:12.5%;right:12.5%;top:19px;height:0;border-top:2.6px solid var(--teal-ink)}
.p13v-fb .st {right:calc(12.5% - 1.3px);top:0;width:2.6px;height:20px;background:var(--teal-ink)}
.p13v-fb .hd {left:calc(12.5% - 1px);top:14px;width:0;height:0;border-top:6px solid transparent;border-bottom:6px solid transparent;border-right:10px solid var(--teal-ink)}
.p13v-fb span {position:absolute;left:50%;top:19px;transform:translate(-50%,-50%);background:var(--bg);border:1px solid #bfe2db;border-radius:999px;padding:3px 20px;font-size:22px;font-weight:800;color:var(--teal-ink);white-space:nowrap;line-height:1.2}

/* 下层三栏 44 : 26 : 30 */
.p13v-low {flex:none;display:grid;grid-template-columns:44fr 26fr 30fr;column-gap:14px;height:404px}
.p13v-panel {min-width:0;min-height:0;display:flex;flex-direction:column;gap:8px;background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px 16px;overflow:hidden}
.p13v-panel .hd {flex:none;display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.p13v-panel .hd h2 {margin:0;font-size:31px;font-weight:800;color:var(--teal-ink);line-height:1.2;white-space:nowrap}
.p13v-panel .hd span {font-size:18px;color:var(--mute);font-weight:650;white-space:nowrap}
.p13v-fig {flex:1;min-height:0;display:flex;align-items:center;justify-content:center}
.p13v-fig svg {display:block;width:100%;height:100%}
.p13v-pcap {flex:none;font-size:18px;font-weight:650;color:#334155;line-height:1.3}
.p13v-kpis3 {flex:none;display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.p13v-kpis3 .k {display:flex;align-items:baseline;justify-content:center;gap:8px;background:#F3F6F8;border-radius:10px;padding:5px 4px}
.p13v-kpis3 b {font:800 38px/1.1 Arial,sans-serif;color:var(--ink);font-variant-numeric:tabular-nums}
.p13v-kpis3 span {font-size:20px;font-weight:750;color:#334155;white-space:nowrap}

/* 底部结论栏 */
.p13v-next {flex:none;display:flex;align-items:center;justify-content:center;gap:16px;background:#142F39;border-radius:12px;padding:10px 20px;color:#fff;white-space:nowrap}
.p13v-next span {font-size:27px;font-weight:800;color:#fff}
.p13v-next i {font-style:normal;font-size:27px;font-weight:800;color:#5EEAD4}
"""

NOTES = "".join([
    "这一页的核心信息：局部化学规律已经显现，但如何跨体系泛化，是下一阶段真正要解决的科学问题；研究重心应从计算方法建设转向化学数据空间建设与物理规律发现。",
    "左栏讲选择性规律。散点是 dr campaign 最终报告的 24 条真实记录（横轴 ΔΔE_rxn，纵轴 ΔΔE‡，均为 dr 分支减主路径，r2SCAN-3c 气相电子能，不是自由能，也不是实验 dr），逐字录入自用户 2026-12-13 粘贴的结果表，存于 assets/literature/p13v4_dr_campaign.json；脚本用 numpy 重算，与报告值逐项核对一致：",
    "组内 19 条 Pearson r = 0.980、Spearman ρ = 0.951、线性 R² = 0.960，回归式 ΔΔE‡ = 0.955·ΔΔE_rxn + 2.143；去掉同结构重复记录（row_055、row_056 同 row_054，row_061 同 row_060）后 16 条 r = 0.978、ρ = 0.962、R² = 0.957（页面主指标）；",
    "排除 7 条主产物立体未被 RPH-P 精确复现的记录后 13 条 r = 0.980、ρ = 0.951、R² = 0.961；外部文献 5 条 r = 0.471、ρ = 0.100、R² = 0.221，去掉 row_051 后 4 条 r = −0.918、ρ = −0.800（符号翻转，说明样本太少、关系不稳定）；全部 24 条 r = 0.697、ρ = 0.585、R² = 0.485。",
    "要如实说明三点。第一，来源字段核查结果：数据表 40_data/datasets/(3+2)数据收集-1.xlsx 的“文章来源”列只有 row_034（10.1021/acs.orglett.0c00905）和 row_035（10.1016/j.tet.2020.131913）填了 DOI，其余 campaign 行该列为空，row_075 / 076 / 077 / 079 不在本地表里；所以“test = 课题组内部、train = 外部文献”仍是暂定对应，图上按 split 标签着色并已标注待确认。",
    "第二，24 / 24 是计算任务完成率，不等于鞍点已全部严格验证，也不等于穷举了所有竞争立体异构路径：row_051 的 dr 鞍点可疑（C–O 3.06 Å / C–C 1.66 Å、虚频 −156.7 cm⁻¹，图中紫环），建议重跑；7 条主产物立体未被精确复现；row_035 的 main L3 已于 2026-12-13 重跑为 30.22（旧坏鞍点值作废）。第三，train 行主反应的生产口径是 L2，表里的 main ΔE‡ 取同层级 L3。这更像 BEP 型的局部能量相关关系，不是已验证的普适规律。",
    "中栏讲产率的多维物理信号。6 个数值取自 21 条带产率标签反应的 Spearman 热图（yield_pct 列）：构象窗口平均能量差 +0.57、TS 虚频 +0.51、反应中心平均夹角 +0.47、TS 成键距离 −0.45、反应能 −0.43、活化能垒 −0.38。",
    "特征名称是简写，精确定义以 RPH-F 数据字典为准，我没有拿到热图原文件，无法逐项核对定义；这些都是单变量相关，没有多重检验校正和显著性，不能说成独立贡献或因果，只能说明构象与过渡态几何值得进一步研究、单一能垒不足以解释产率。",
    "右栏讲数据空间。578 个确认候选 DOI、93 篇归档文献、50 行提取反应记录，口径见 SOURCES_P13。瓶颈不是文献数量，而是来源可靠、条件完整、机理一致、物理计算可比的结构化反应数据：课题组内部实验提供机制深度，外部文献提供化学广度。",
    "后续验证要按文献来源、底物骨架、反应系列分组（leave-one-reaction-family-out、leave-one-paper-out），不能只靠随机划分。倒金字塔是定性示意，层宽不代表实际数量；Phorbol 只展示既有 5/7/6/3 骨架（A 环紫色、B 环青色），关键环化前体结构仍缺素材，尚未绘制。",
    "实现状态照旧：RPH-M 目前只有 B0–B3 产率基线，活化效率与 QC 基线残差校正属于路线图 M2/M3；预测与湿实验验证均为下一阶段工作。",
])

HTML = (
    '<section class="slide" id="p13" data-title="从局部反应规律到未知化学空间的发现">\n'
    '  <header class="page-head"><div class="eyeline">论文科学主线与下一阶段计划</div>'
    '<h1 class="p13v-h1">从局部反应规律到未知化学空间的发现</h1>'
    '<p class="p13v-sub">物理规律提炼 · 跨体系泛化 · 实验验证</p></header>\n'
    '  <div class="page-body"><div class="p13v">\n'
    '    <div class="p13v-stage">\n'
    f'{cards}\n'
    '    </div>\n'
    '    <div class="p13v-fb"><i class="ln"></i><i class="st"></i><i class="hd"></i><span>实验反馈 · 数据扩充 · 模型校准</span></div>\n'
    '    <div class="p13v-low">\n'
    '      <div class="p13v-panel"><div class="hd"><h2>初步选择性规律：同系列 vs 跨体系</h2><span>24 / 24 条已计算（完成率）</span></div>'
    f'<div class="p13v-fig">{fig_select()}</div>'
    '<div class="p13v-pcap">ΔΔE_rxn → ΔΔE‡，24 条竞争立体路径（r2SCAN-3c 气相电子能），非实验 dr<br>'
    '按 split 标签着色，来源字段待确认（仅 2 条有 DOI）· 外部仅 5 条</div></div>\n'
    '      <div class="p13v-panel"><div class="hd"><h2>实验产率的多维物理信号</h2><span>n = 21</span></div>'
    f'<div class="p13v-fig">{fig_yield()}</div>'
    '<div class="p13v-pcap">单变量相关，不代表独立贡献或因果 · 特征定义以 RPH-F 数据字典为准</div></div>\n'
    '      <div class="p13v-panel"><div class="hd"><h2>高质量结构化数据空间</h2><span>阶段文献资源</span></div>'
    '        <div class="p13v-kpis3"><div class="k"><b>578</b><span>候选 DOI</span></div><div class="k"><b>93</b><span>归档文献</span></div><div class="k"><b>50</b><span>提取反应</span></div></div>'
    f'<div class="p13v-fig">{fig_space()}</div>'
    '<div class="p13v-pcap">瓶颈不在文献数量，而在来源可靠、条件完整、机理一致、计算可比的结构化反应数据</div></div>\n'
    '    </div>\n'
    '    <div class="p13v-next"><span>局部规律提炼</span><i>→</i><span>高质量结构化数据空间</span><i>→</i><span>跨体系泛化</span><i>→</i><span>未知反应发现</span></div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div>统计口径、数据来源与结构出处见演讲备注　·　预测与湿实验验证为下一阶段工作，尚未完成</div><b>13/15</b></footer>\n'
    f'  <div class="notes">{NOTES}</div>\n'
    '</section>\n'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF"
import re
css_a = raw.index("/* ---- P13 · ")
css_b = raw.index("/* ---- P12 · ", css_a)
sels = re.findall(r"^(\.[\w-]+|#\w+)", raw[css_a:css_b], re.M)
assert all(s.startswith((".p13", "#p13")) for s in sels), sorted(set(sels))
assert raw.count("/* ---- P13 · ") == 1
h_a = raw.index('<section class="slide" id="p13"')
h_b = raw.index('<section class="slide" id="p14"', h_a)
assert raw.count('<section class="slide" id="p13"') == 1 and raw[h_a:h_b].rstrip().endswith("</section>")
patched = raw[:css_a] + CSS.replace("\n", "\r\n") + raw[css_b:h_a] + HTML.replace("\n", "\r\n") + raw[h_b:]
assert "\n" not in patched.replace("\r\n", "") and "\ufeff" not in patched
with open(HTML_PATH, "w", encoding="utf-8", newline="") as f:
    f.write(patched)
print(f"Patched index2.html (fig sizes {HW}x{HH}): {len(raw)} -> {len(patched)} chars (pure CRLF)")
