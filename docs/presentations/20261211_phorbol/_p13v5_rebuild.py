# -*- coding: utf-8 -*-
"""P13 v5：「上四下二」布局——上半部分讲论文科学主线，下半部分讲科学发现与下一阶段计划。

上半：四张科学目标卡沿用既有真实科研图（只删图内冗余数据标签，细节转入演讲备注），每卡一图一句；保留实验反馈箭头。
下半 58 : 42：
  左  阶段性发现｜同系列规律与跨体系差异——dr campaign 24 条真实记录的 ΔΔE_rxn → ΔΔE‡ 散点（完整保留散点、拟合线、
      重复记录空心圈、row_051 紫环），突出组内去重 R² = 0.957 与组内 / 外部 Spearman ρ 对照；
  右 下一阶段｜高质量反应数据空间——578 / 93 / 50、三层环系倒金字塔、既有 Phorbol 骨架、两类数据来源与核心结论。
原中栏「实验产率的多维物理信号」整块移出（内容转入演讲备注）。

数据口径（务必如实讲）：
  * 24 条记录逐字录入自用户 2026-12-13 粘贴的 dr campaign 最终报告结果表（assets/literature/p13v4_dr_campaign.json），
    统计量由本脚本重算并与报告值逐项核对一致；
  * 来源字段核查：数据表「文章来源」列只有 row_034 / row_035 有 DOI，其余为空——图例按 split 标签着色，
    “组内 / 外部”只是暂定对应，带 * 号并在图下注明，不允许直接假定等价；
  * 不重造散点数据；Phorbol 只用既有真实骨架，关键环化前体结构仍缺素材（不绘制）。
仅替换 index2.html 中 P13 专属 CSS 块与 <section id="p13"> 块。
用法：python _p13v5_rebuild.py [左栏图宽 右栏图宽 左栏图高 右栏图高]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
LIT = HERE / "assets" / "literature"
SVGS = json.loads((LIT / "p13v3_svgs.json").read_text(encoding="utf-8"))
DRJ = json.loads((LIT / "p13v4_dr_campaign.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(HERE))
import _p13v3_figs as v3  # 复用既有 Phorbol 骨架高亮函数（不改科学内容）

# ---------------------------------------------------------------- 数据与统计（与 v4 相同：重算并核对）
DR = DRJ["rows"]
DUP, STEREO7, SUSPECT = set(DRJ["duplicates"]), set(DRJ["stereo_not_reproduced"]), DRJ["suspect_saddle"]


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


assert len(DR) == 24 and sum(r["split"] == "train" for r in DR) == 5
for _r in DR:
    assert abs((_r["dr"] - _r["main"]) - _r["dd"]) < 0.011 + 1e-9 and abs((_r["drx"] - _r["mainx"]) - _r["ddx"]) < 0.011 + 1e-9, _r["row"]
ST = {"test19": _stats([r for r in DR if r["split"] == "test"]),
      "test16": _stats([r for r in DR if r["split"] == "test" and r["row"] not in DUP]),
      "train5": _stats([r for r in DR if r["split"] == "train"])}
_CLAIM = {"test19": (0.980, 0.951, 0.960, 0.955, 2.143), "test16": (0.978, 0.962, 0.957), "train5": (0.471, 0.100, 0.221)}
for _k, _c in _CLAIM.items():
    _s = ST[_k]
    _got = (_s["r"], _s["rho"], _s["R2"]) + ((_s["slope"], _s["inter"]) if len(_c) == 5 else ())
    assert all(abs(g - c) < 6e-4 for g, c in zip(_got, _c)), (_k, _got, _c)

GREEN, GREEN_BG, GREEN_BD = "#15803D", "#EAF6EE", "#B8DEC5"
ORANGE, ORANGE_BG, ORANGE_BD = "#D97706", "#FDF1DF", "#F0C894"
PURPLE, GRAY = "#6D28D9", "#64748B"
INK, MUTE = "#142F39", "#54707A"
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"
NUM = "Arial,'Segoe UI',sans-serif"

HW = [int(x) for x in sys.argv[1:3]] or [979, 697]
HH = [int(x) for x in sys.argv[3:5]] or [313, 252]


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


def shift_text(svg, key, dy=4):
    """把指定文字整体下移 dy（消除行框越界）。"""
    def repl(m):
        return m.group(0) if key not in m.group(0) else re.sub(r'y="([\d.]+)"', lambda k: f'y="{float(k.group(1)) + dy:g}"', m.group(0), count=1)
    return re.sub(r"<text\b[^>]*>.*?</text>", repl, svg, flags=re.S)


def strip_texts(svg, keys):
    """删除图内冗余数据标签（整段 <text> 移除，细节转入演讲备注）。"""
    def repl(m):
        inner = re.sub(r"<[^>]+>", "", m.group(0))
        return "" if any(k in inner for k in keys) else m.group(0)
    out = re.sub(r"<text\b[^>]*>.*?</text>", repl, svg, flags=re.S)
    assert out.count("<text") == svg.count("<text") - len(keys), (svg.count("<text"), out.count("<text"))
    return out


# ====================================================================== 左下：真实散点（视觉中心）
def fig_scatter():
    W, H = HW[0], HH[0]
    X0, X1, Y0, Y1 = 64, 700, 22, H - 52
    XD, YD = (-8.0, 23.0), (-10.0, 17.0)
    X = lambda v: X0 + (v - XD[0]) * (X1 - X0) / (XD[1] - XD[0])
    Y = lambda v: Y1 - (v - YD[0]) * (Y1 - Y0) / (YD[1] - YD[0])
    s = []
    for v in (-5, 0, 5, 10, 15, 20):
        s.append(ln(X(v), Y0, X(v), Y1, "#9DB3B8" if v == 0 else "#D5DEE3", 1.3 if v == 0 else 1))
        s.append(t(X(v), Y1 + 22, str(v).replace("-", "−"), 17, MUTE, 700, "middle", NUM))
    for v in (-5, 0, 5, 10, 15):
        s.append(ln(X0, Y(v), X1, Y(v), "#9DB3B8" if v == 0 else "#D5DEE3", 1.3 if v == 0 else 1))
        s.append(t(X0 - 9, Y(v) + 6, str(v).replace("-", "−"), 17, MUTE, 700, "end", NUM))
    s.append(ln(X0, Y1, X1, Y1, "#9DB3B8", 1.6) + ln(X0, Y0, X0, Y1, "#9DB3B8", 1.6))
    s.append(t((X0 + X1) / 2, Y1 + 44, "ΔΔE_rxn（kcal/mol，电子能）", 17, INK, 750, "middle"))
    s.append(f'<text x="18" y="{(Y0 + Y1) / 2:.1f}" font-size="17" fill="{INK}" font-weight="750" text-anchor="middle" '
             f'transform="rotate(-90 18 {(Y0 + Y1) / 2:.1f})">ΔΔE‡（kcal/mol，电子能）</text>')
    a, b = ST["test19"]["slope"], ST["test19"]["inter"]
    s.append(ln(X(-8), Y(a * -8 + b), X(15.5), Y(a * 15.5 + b), GREEN, 2.6, "9 6"))
    for r in DR:
        if r["row"] == SUSPECT:
            s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="14" fill="none" stroke="{PURPLE}" stroke-width="3"/>')
        s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="8" fill="{GREEN if r["split"] == "test" else ORANGE}" stroke="#fff" stroke-width="1.6"/>')
    for r in DR:
        if r["row"] in DUP:
            s.append(f'<circle cx="{X(r["ddx"]):.1f}" cy="{Y(r["dd"]):.1f}" r="12" fill="none" stroke="{GREEN}" stroke-width="1.5" opacity="0.75"/>')
    s.append(t(X(DR[4]["ddx"]) - 20, Y(DR[4]["dd"]) + 28, "row_051", 16, PURPLE, 800, "end", NUM))
    # 图例（右下空白区，单列四行；按 split 标签，组内/外部为暂定对应，带 * 号）
    lx, ly = 452, Y1 - 92
    s.append(f'<circle cx="{lx}" cy="{ly}" r="8" fill="{GREEN}"/>' + t(lx + 16, ly + 6, "组内*（test，19）", 17, INK, 700))
    s.append(f'<circle cx="{lx}" cy="{ly + 26}" r="8" fill="{ORANGE}"/>' + t(lx + 16, ly + 32, "外部*（train，5）", 17, INK, 700))
    s.append(f'<circle cx="{lx}" cy="{ly + 52}" r="7.5" fill="none" stroke="{GREEN}" stroke-width="1.5"/>' + t(lx + 16, ly + 58, "重复记录", 17, INK, 700))
    s.append(f'<circle cx="{lx}" cy="{ly + 78}" r="9" fill="none" stroke="{PURPLE}" stroke-width="2.6"/>' + t(lx + 16, ly + 84, "可疑鞍点", 17, INK, 700))
    # 核心统计（图右侧独立一栏）
    cx = 736
    s.append(t(cx, 22, "组内* 线性回归 R²", 18, "#166534", 750))
    s.append(t(cx, 96, "R²", 30, GREEN, 800, "start", NUM) + t(cx + 50, 96, f"{ST['test16']['R2']:.3f}", 64, GREEN, 800, "start", NUM))
    s.append(t(cx, 140, "去重后 n = 16", 17, "#334155", 700))
    s.append(ln(cx, 152, W - 8, 152, "#D5DEE3", 1.2))
    s.append(t(cx, 186, f"ρ {ST['test16']['rho']:.3f}", 38, GREEN, 800, "start", NUM) + t(cx + 170, 186, "组内*", 18, "#166534", 750))
    s.append(t(cx, 248, f"ρ {ST['train5']['rho']:.3f}", 38, ORANGE, 800, "start", NUM) + t(cx + 170, 248, "外部*", 18, "#8a3f08", 750))
    s.append(t(cx, 278, "Spearman ρ 同指标对照", 16, MUTE, 700))
    return wrap("".join(s), W, H)


# ====================================================================== 右下：下一阶段数据空间
def fig_space():
    W, H = HW[1], HH[1]
    ph, vb = v3.phorbol_highlighted()
    defs = head("p13v5-p", PURPLE) + head("p13v5-g", MUTE)
    c1w = 330
    s = [rect(0, 0, c1w, 34, GREEN_BG, "none", 9), t(c1w / 2, 24, "课题组实验｜机理深度", 20, GREEN, 800, "middle"),
         rect(c1w + 16, 0, W - c1w - 16, 34, ORANGE_BG, "none", 9), t((c1w + 16 + W) / 2, 24, "外部文献实验｜化学广度", 20, ORANGE, 800, "middle")]
    for x in (c1w / 2, (c1w + 16 + W) / 2):
        s.append(ln(x, 36, x, 44, MUTE, 1.6).replace("/>", ' marker-end="url(#p13v5-g)"/>'))
    tiers = [("分子间 [3+2]", "丰富", 380, "#DFF1EC", "#075C54"),
             ("5–6 元并环", "较多", 322, "#E3ECF6", "#1D4ED8"),
             ("7–11 元中环", "稀缺", 264, PURPLE, "#FFFFFF")]
    y = 54
    for name, note, w, bg, fg in tiers:
        x = 190 - w / 2
        s.append(f'<polygon points="{x:.1f},{y} {x + w:.1f},{y} {x + w - 10:.1f},{y + 42} {x + 10:.1f},{y + 42}" fill="{bg}"/>')
        s.append(f'<text x="190" y="{y + 28}" text-anchor="middle" fill="{fg}"><tspan font-size="22" font-weight="800">{esc(name)}</tspan>'
                 f'<tspan dx="10" font-size="17" font-weight="700">{esc(note)}</tspan></text>')
        y += 50
    s.append(t(190, 222, "定性分布示意", 16, "#A35D43", 800, "middle"))
    s.append(ln(392, 125, 402, 125, PURPLE, 2.4, "5 4").replace("/>", ' marker-end="url(#p13v5-p)"/>'))
    s.append(v3.nest((ph, 720, 560), 410, 34, 287, 168).replace('viewBox="0 0 720 560"', f'viewBox="{vb}"'))
    s.append(t(553, 222, "Phorbol 5/7/6/3 骨架", 17, INK, 800, "middle"))
    s.append(t(553, 246, "面向 Phorbol 关键中环反应发现", 18, PURPLE, 800, "middle"))
    return wrap("".join(s), W, H, defs)


# ====================================================================== 上层四卡（沿用真实科研图；图内冗余数据标签移入备注）
CARD_FIGS = {
    "profiles": strip_texts(SVGS["profiles"], ["8 条验真反应", "ΔE‡ 13.6–39.5", "r2SCAN-3c", "ΔE_rxn -29 ~ -10"]),
    "space": SVGS["space"],
    "parity": shift_text(strip_texts(SVGS["parity"], ["7 条验真反应 · MAD 0.7", "最大偏差 1.8 kcal/mol"]), "xTB 能垒 → DFT 验真能垒", 5),
    "loop": SVGS["loop"],
}
CARDS = [
    ("a", "01", "阐释反应规律", "profiles", "提炼物理规律"),
    ("b", "02", "拓展化学空间", "space", "设计未知反应"),
    ("c", "03", "预测反应可行性", "parity", "产率与选择性"),
    ("d", "04", "实验验证闭环", "loop", "合成与模型校准"),
]
cards = "\n".join(
    f'      <div class="p13v-sc {cls}"><div class="p13v-hd"><span class="n">{num}</span><h3>{title}</h3></div>'
    f'<div class="p13v-fig">{CARD_FIGS[fig]}</div><p class="p13v-ccap">{cap}</p></div>'
    for cls, num, title, fig, cap in CARDS)

CSS = """/* ---- P13 · 论文科学主线（上四）+ 科学发现与下一阶段（下二 58:42） ---- */
#p13 {padding:28px 76px 20px;gap:12px}
.p13v-h1 {font-size:56px !important;line-height:1.16 !important;margin:2px 0 0 !important}
.p13v-sub {margin:4px 0 0;font-size:26px;color:var(--sub);line-height:1.36;font-weight:500}
.p13v {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}
.p13v-stage {flex:none;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));column-gap:18px}
.p13v-sc {position:relative;display:flex;flex-direction:column;min-width:0;background:#fff;border:1px solid var(--line);border-top:5px solid var(--c);border-radius:14px;padding:8px 12px 10px}
.p13v-sc.a {--c:#2563eb}.p13v-sc.b {--c:#0f766e}.p13v-sc.c {--c:#3b5fa3}.p13v-sc.d {--c:#d97706}
.p13v-sc + .p13v-sc::before {content:"";position:absolute;left:-15px;top:50%;width:11px;height:2.6px;background:var(--teal-ink)}
.p13v-sc + .p13v-sc::after {content:"";position:absolute;left:-6px;top:50%;transform:translateY(-50%);border-left:8px solid var(--teal-ink);border-top:5.5px solid transparent;border-bottom:5.5px solid transparent}
.p13v-hd {flex:none;display:flex;align-items:center;gap:10px;height:40px}
.p13v-hd .n {flex:none;font:800 18px/1 Arial,sans-serif;color:#fff;background:var(--c);padding:6px 9px;border-radius:7px;letter-spacing:.04em}
.p13v-hd h3 {font-size:31px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p13v-stage .p13v-fig {flex:none;height:176px;margin:6px 0 4px;overflow:hidden}
.p13v-stage .p13v-fig svg {display:block;width:100%;height:100%}
.p13v-ccap {flex:none;margin:0;font-size:25px;font-weight:750;color:#1F2937;line-height:1.3;text-align:center;white-space:nowrap}
.p13v-fb {flex:none;position:relative;height:28px;margin:-2px 0}
.p13v-fb i {position:absolute;display:block}
.p13v-fb .ln {left:12.5%;right:12.5%;top:19px;height:0;border-top:2.6px solid var(--teal-ink)}
.p13v-fb .st {right:calc(12.5% - 1.3px);top:0;width:2.6px;height:20px;background:var(--teal-ink)}
.p13v-fb .hd {left:calc(12.5% - 1px);top:14px;width:0;height:0;border-top:6px solid transparent;border-bottom:6px solid transparent;border-right:10px solid var(--teal-ink)}
.p13v-fb span {position:absolute;left:50%;top:19px;transform:translate(-50%,-50%);background:var(--bg);border:1px solid #bfe2db;border-radius:999px;padding:3px 20px;font-size:22px;font-weight:800;color:var(--teal-ink);white-space:nowrap;line-height:1.2}

/* 下层两栏 58 : 42（无嵌套边框） */
.p13v-low {flex:1;min-height:0;display:grid;grid-template-columns:58fr 42fr;column-gap:20px}
.p13v-panel {min-width:0;min-height:0;display:flex;flex-direction:column;gap:8px;background:#fff;border-radius:16px;padding:14px 18px;overflow:hidden}
.p13v-panel .hd {flex:none;display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.p13v-panel .hd h2 {margin:0;font-size:31px;font-weight:800;color:var(--teal-ink);line-height:1.2;white-space:nowrap}
.p13v-panel .hd span {font-size:18px;color:var(--mute);font-weight:650;white-space:nowrap}
.p13v-fig {flex:1;min-height:0;display:flex;align-items:center;justify-content:center}
.p13v-fig svg {display:block;width:100%;height:100%}
.p13v-concl {flex:none;font-size:23px;font-weight:800;color:var(--ink);line-height:1.3;text-align:center;white-space:nowrap}
.p13v-foot {flex:none;font-size:16px;font-weight:650;color:var(--mute);line-height:1.3;text-align:center;white-space:nowrap}
.p13v-kpis3 {flex:none;display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.p13v-kpis3 .k {display:flex;align-items:baseline;justify-content:center;gap:8px;background:#F3F6F8;border-radius:12px;padding:6px 4px}
.p13v-kpis3 b {font:800 48px/1.1 Arial,sans-serif;color:var(--ink);font-variant-numeric:tabular-nums}
.p13v-kpis3 span {font-size:20px;font-weight:750;color:#334155;white-space:nowrap}

/* 底部结论栏 */
.p13v-next {flex:none;display:flex;align-items:center;justify-content:center;gap:16px;background:#142F39;border-radius:12px;padding:10px 20px;color:#fff;white-space:nowrap}
.p13v-next span {font-size:27px;font-weight:800;color:#fff}
.p13v-next i {font-style:normal;font-size:27px;font-weight:800;color:#5EEAD4}
"""

NOTES = "".join([
    "这一页分上下两部分：上半讲论文科学主线（四个模块各一张真实科研图加一句话），下半讲阶段性科学发现与下一阶段计划。核心信息：局部化学规律已经初步建立，跨体系泛化仍待验证；研究重心应从计算方法建设转向高质量反应数据空间建设与物理规律发现。",
    "【上半四卡图内信息的出处】01 阐释反应规律：[3+2] 实测批次中 8 条几何来源无缺陷反应的 R→TS→P 能量曲线（r2SCAN-3c//B97-3c，气相电子能；ΔE‡ 13.6–39.5、ΔE_rxn −29 ~ −10 kcal/mol；R/TS/P 三点为实测值，曲线为示意连线）。"
    "02 拓展化学空间：左侧四个产物均为数据集真实提取记录，“文献未报道 / 设计目标（复杂中环、多环骨架、多官能团）”是设计目标而不是已有结果。"
    "03 预测反应可行性：7 条验真反应的 xTB（L3）与 DFT（L2）能垒对照，MAD 0.72、最大偏差 1.84 kcal/mol；这只说明理论级别一致性，不是产率或选择性的预测精度。"
    "04 实验验证闭环：首批验证对象 real_nitrone_001，湿实验与数据回流尚未开展。",
    "【左下散点】dr campaign 最终报告的 24 条真实记录（横轴 ΔΔE_rxn，纵轴 ΔΔE‡，均为 dr 分支减主路径，r2SCAN-3c 气相电子能，不是自由能，也不是实验 dr），逐字录入自用户 2026-12-13 粘贴的结果表，存于 assets/literature/p13v4_dr_campaign.json；统计量由脚本重算并与报告值一致。"
    "组内 19 条 Pearson r = 0.980、Spearman ρ = 0.951、线性 R² = 0.960，回归式 ΔΔE‡ = 0.955·ΔΔE_rxn + 2.143；去掉同结构重复记录（row_055、row_056 同 row_054，row_061 同 row_060）后 16 条 r = 0.978、ρ = 0.962、R² = 0.957（页面主指标）；外部 5 条 r = 0.471、ρ = 0.100、R² = 0.221，去掉 row_051 后 4 条 r = −0.918、ρ = −0.800（符号翻转，样本太少）；全部 24 条 r = 0.697、ρ = 0.585、R² = 0.485。",
    "来源字段务必如实说明：图例按 split 标签着色（test / train），“组内 / 外部”带 * 号，只是暂定对应。核查结果：数据表 40_data/datasets/(3+2)数据收集-1.xlsx 的“文章来源”列只有 row_034 和 row_035 填了 DOI，其余 campaign 行为空，row_075 / 076 / 077 / 079 不在本地表里；48 号以后的邻行出现过实验人员姓名（LYY、问哥），可作旁证但不是这 24 条自身的来源记录。正式汇报前必须补齐来源。"
    "另外：24 / 24 是计算任务完成率（不是鞍点验证率，也不等于穷举所有竞争立体异构路径）；row_051 的 dr 鞍点可疑（C–O 3.06 Å / C–C 1.66 Å、虚频 −156.7 cm⁻¹，图中紫环），建议重跑；7 条主产物立体未被 RPH-P 精确复现；row_035 的 main L3 已于 2026-12-13 重跑为 30.22；train 行主反应的生产口径是 L2。这更像 BEP 型的局部能量相关关系，不是已验证的普适规律。",
    "【已移出本页的内容】原中栏“实验产率的多维物理信号”：21 条带产率标签反应的 Spearman 热图（yield_pct 列）中，构象窗口平均能量差 +0.57、TS 虚频 +0.51、反应中心平均夹角 +0.47、TS 成键距离 −0.45、反应能 −0.43、活化能垒 −0.38；特征名称是简写，定义以 RPH-F 数据字典为准（未核对），均为单变量相关，不代表独立贡献或因果。建议归入 P11 / P12 的结果展示。",
    "【右下数据空间】578 个确认候选 DOI、93 篇归档文献、50 行提取反应记录，口径见 SOURCES_P13；倒金字塔是定性示意；Phorbol 只展示既有 5/7/6/3 骨架（A 环紫色、B 环青色），关键环化前体结构仍缺素材，尚未绘制。后续验证要按文献来源、底物骨架、反应系列分组（leave-one-reaction-family-out、leave-one-paper-out），不能只靠随机划分。"
    "实现状态照旧：RPH-M 目前只有 B0–B3 产率基线；预测与湿实验验证均为下一阶段工作。",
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
    '      <div class="p13v-panel"><div class="hd"><h2>阶段性发现｜同系列规律与跨体系差异</h2><span>24 条竞争立体路径</span></div>'
    f'<div class="p13v-fig">{fig_scatter()}</div>'
    '<div class="p13v-concl">同系列物理规律初步建立，跨体系泛化仍待验证。</div>'
    '<div class="p13v-foot">* 组内 / 外部为暂定对应：按 split 标签着色，来源字段待核实（24 条中仅 2 条有 DOI）</div></div>\n'
    '      <div class="p13v-panel"><div class="hd"><h2>下一阶段｜高质量反应数据空间</h2><span>阶段文献资源</span></div>'
    '        <div class="p13v-kpis3"><div class="k"><b>578</b><span>候选 DOI</span></div><div class="k"><b>93</b><span>归档文献</span></div><div class="k"><b>50</b><span>提取反应</span></div></div>'
    f'<div class="p13v-fig">{fig_space()}</div>'
    '<div class="p13v-concl">拓展高质量结构化反应数据，实现跨体系泛化。</div></div>\n'
    '    </div>\n'
    '    <div class="p13v-next"><span>局部规律提炼</span><i>→</i><span>高质量数据拓展</span><i>→</i><span>跨体系泛化</span><i>→</i><span>未知反应发现</span></div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div>预测与实验验证为下一阶段工作，尚未完成</div><b>13/15</b></footer>\n'
    f'  <div class="notes">{NOTES}</div>\n'
    '</section>\n'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF"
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
