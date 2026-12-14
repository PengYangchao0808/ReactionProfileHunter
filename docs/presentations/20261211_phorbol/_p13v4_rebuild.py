# -*- coding: utf-8 -*-
"""P13 v4：把科学叙事改为“局部规律已经显现，跨体系泛化是下一阶段的科学问题”。

下层改为 44 : 26 : 30 三栏：
  左  初步选择性规律——组内 / 外部文献的相关统计对比；
  中  实验产率的多维物理信号——6 项特征的 Spearman ρ 横向条形图；
  右 高质量结构化数据空间——578 / 93 / 50、两类数据来源、复杂中环稀缺倒金字塔与既有 Phorbol 骨架。

数据口径（务必如实讲）：
  * 左、中两栏的统计量全部逐字取自用户 2026-12-13 的 dr campaign 复算结果与产率 Spearman 热图摘录（见 SPECS），
    本脚本没有拿到逐记录明细，因此没有绘制逐点散点，也没有重算这些统计量；
  * 分组暂按 test / train 对应“课题组内部 / 外部文献”，来源字段尚未核对；
  * 右栏 578 / 93 / 50 沿用 SOURCES_P13.md §1 的真实清单统计；Phorbol 前体结构仍缺失（不绘制）。
仅替换 index2.html 中 P13 专属 CSS 块与 <section id="p13"> 块。
用法：python _p13v4_rebuild.py [左栏图高 [中栏图高 [右栏图高]]]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
LIT = HERE / "assets" / "literature"
SVGS = json.loads((LIT / "p13v3_svgs.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(HERE))
import _p13v3_figs as v3  # 复用既有 Phorbol 骨架高亮函数（不改科学内容）

# ---------------------------------------------------------------- 用户 2026-12-13 复算结果（逐字采用，未在本脚本重算）
SELECT = [  # (组别, 标签, n, Pearson r, Spearman ρ)
    ("in", "组内全部", 19, 0.980, 0.951),
    ("in", "组内去重", 16, 0.978, 0.962),
    ("in", "组内排除立体存疑", 13, 0.980, 0.951),
    ("ex", "外部文献", 5, 0.471, 0.100),
    ("ex", "外部去 row_051", 4, -0.918, -0.800),
    ("all", "全部记录", 24, 0.697, 0.585),
]
R2_IN19, R2_IN16 = 0.960, 0.957           # 线性回归 R²
YIELD = [  # (特征名称（用户原文简写）, Spearman ρ)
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
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{d}/>'


def wrap(inner, w, h, defs=""):
    d = f"<defs>{defs}</defs>" if defs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" fill="none" font-family="{FONT}" aria-hidden="true">{d}{inner}</svg>'


def head(mid, color):
    return (f'<marker id="{mid}" markerWidth="12" markerHeight="12" refX="9" refY="6" orient="auto" markerUnits="userSpaceOnUse">'
            f'<path d="M1 1.5L11 6L1 10.5Z" fill="{color}"/></marker>')


COL = {"in": (GREEN, GREEN_BG), "ex": (ORANGE, ORANGE_BG), "all": (GRAY, "#EEF2F5")}


# ====================================================================== 左栏：组内 / 外部相关统计对比
def fig_select():
    W, H = HW[0], HH[0]
    s = []
    # KPI 行（数值取自用户 2026-12-13 复算结果；只放主指标，避免与下方逐行数值重复）
    s.append(rect(0, 0, 420, 76, GREEN_BG, GREEN_BD))
    s.append(t(16, 66, f"R² {R2_IN16:.3f}", 44, GREEN, 800, "start", NUM))
    s.append(t(236, 31, "组内去重 · n = 16", 17, "#166534", 750))
    s.append(t(236, 62, "r 0.978 · ρ 0.962", 20, GREEN, 800, "start", NUM))
    s.append(rect(430, 0, W - 430, 76, "#F3F6F8", "#E2E8F0"))
    s.append(t(430 + (W - 430) / 2, 18, "计算任务完成率", 15, "#334155", 750, "middle"))
    s.append(t(430 + (W - 430) / 2, 51, "24 / 24", 26, INK, 800, "middle", NUM))
    s.append(t(430 + (W - 430) / 2, 73, "条竞争立体路径（非验证率）", 14, MUTE, 700, "middle"))
    # 统计对比图：横条 = Spearman ρ，圆点 = Pearson r
    x0, sc = 378, 162
    s.append(t(0, 106, "▌ Spearman ρ（条）", 16, MUTE, 700) + t(168, 106, "● Pearson r（点）", 16, MUTE, 700))
    s.append(t(326, 106, "■ 组内", 16, GREEN, 800) + t(386, 106, "■ 外部文献", 16, ORANGE, 800) + t(482, 106, "■ 全部", 16, GRAY, 800))
    for v in (-1, -0.5, 0, 0.5, 1):
        x = x0 + sc * v
        s.append(ln(x, 110, x, 252, "#D5DEE3" if v else "#9DB3B8", 1))
        s.append(t(x, 268, ("−" if v < 0 else "") + (str(abs(v)).rstrip("0").rstrip(".") if v else "0"), 15, MUTE, 700, "middle", NUM))
    y = 112
    for grp, lab, n, r, rho in SELECT:
        col, bg = COL[grp]
        cy = y + 10
        a_, b_ = x0 + sc * min(rho, 0), x0 + sc * max(rho, 0)
        s.append(f'<rect x="{a_:.1f}" y="{cy - 6:.1f}" width="{max(b_ - a_, 2):.1f}" height="12" rx="4" fill="{col}" opacity="0.35"/>')
        s.append(f'<circle cx="{x0 + sc * r:.1f}" cy="{cy}" r="5.5" fill="{col}" stroke="#fff" stroke-width="1.6"/>')
        s.append(t(0, cy + 6, f"{lab} ({n})", 17, INK, 700))
        s.append(t(556, cy + 6, f"r {r:+.3f}｜ρ {rho:+.3f}".replace("-", "−"), 16, col, 800, "start", NUM))
        y += 24
    return wrap("".join(s), W, H)


# ====================================================================== 中栏：实验产率的 Spearman ρ（n = 21）
def fig_yield():
    W, H = HW[1], HH[1]
    x0, sc = 150, 270
    s = [t(0, 22, "与实验产率的 Spearman ρ（n = 21）", 22, INK, 800)]
    for v in (-0.4, -0.2, 0, 0.2, 0.4, 0.6):
        x = x0 + sc * v
        s.append(ln(x, 48, x, 240, "#D5DEE3" if v else "#9DB3B8", 1))
        s.append(t(x, 44, ("−" if v < 0 else ("+" if v else "")) + f"{abs(v):.1f}".replace("-", "−"), 16, MUTE, 700, "middle", NUM))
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
.p13v-lg i {display:inline-block;width:11px;height:11px;border-radius:3px;margin:0 5px 0 8px;vertical-align:-1px}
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

NOTES = (
    "这一页的核心信息：局部化学规律已经显现，但如何跨体系泛化，是下一阶段真正要解决的科学问题；研究重心应从计算方法建设转向化学数据空间建设与物理规律发现。"
    "左栏讲选择性规律。统计量来自 2026-12-13 的 24 条 dr campaign 复算（竞争立体路径的 ΔΔE_rxn 对 ΔΔE‡，电子能量差，不是自由能，也不是实验 dr）："
    "组内 19 条 Pearson r = 0.980、Spearman ρ = 0.951、线性 R² = 0.960，回归式 ΔΔE‡ = 0.955·ΔΔE_rxn + 2.143；去掉已知重复结构后 16 条 r = 0.978、ρ = 0.962、R² = 0.957（页面主指标）；"
    "排除主产物立体未精确复现记录后 13 条 r = 0.980、ρ = 0.951、R² = 0.961；外部文献 5 条 r = 0.471、ρ = 0.100、R² = 0.221，去掉可疑鞍点 row_051 后 4 条 r = −0.918、ρ = −0.800（符号翻转，说明样本太少、关系不稳定）；全部 24 条 r = 0.697、ρ = 0.585、R² = 0.485。"
    "要如实说明三点：第一，分组暂按 test / train 对应“课题组内部 / 外部文献”，来源字段尚未核对；第二，逐记录散点图尚未绘制，因为 dr campaign 明细文件不在当前工作区，页面上只有这些统计量，拿到明细后要补上散点并重算核对；"
    "第三，24 / 24 是计算任务完成率，不等于鞍点已全部严格验证，也不等于穷举了所有竞争立体异构路径——仍有 row_051 可疑鞍点和 7 条主产物立体未精确复现记录。这更像 BEP 型的局部能量相关关系，不是已验证的普适规律。"
    "中栏讲产率的多维物理信号。6 个数值取自 21 条带产率标签反应的 Spearman 热图（yield_pct 列）：构象窗口平均能量差 +0.57、TS 虚频 +0.51、反应中心平均夹角 +0.47、TS 成键距离 −0.45、反应能 −0.43、活化能垒 −0.38。"
    "特征名称是简写，精确定义以 RPH-F 数据字典为准，我这次没有拿到热图原文件，无法逐项核对定义；这些都是单变量相关，没有多重检验校正和显著性，不能说成独立贡献或因果，只能说明构象与过渡态几何值得进一步研究、单一能垒不足以解释产率。"
    "右栏讲数据空间。578 个确认候选 DOI、93 篇归档文献、50 行提取反应记录，口径见 SOURCES_P13。瓶颈不是文献数量，而是来源可靠、条件完整、机理一致、物理计算可比的结构化反应数据：课题组内部实验提供机制深度，外部文献提供化学广度。"
    "后续验证要按文献来源、底物骨架、反应系列分组（leave-one-reaction-family-out、leave-one-paper-out），不能只靠随机划分。倒金字塔是定性示意，层宽不代表实际数量；Phorbol 只展示既有 5/7/6/3 骨架（A 环紫色、B 环青色），关键环化前体结构仍缺素材，尚未绘制。"
    "实现状态照旧：RPH-M 目前只有 B0–B3 产率基线，活化效率与 QC 基线残差校正属于路线图 M2/M3；预测与湿实验验证均为下一阶段工作。"
)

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
    '      <div class="p13v-panel"><div class="hd"><h2>初步选择性规律：同系列 vs 跨体系</h2><span>ΔΔE_rxn → ΔΔE‡ · n = 24</span></div>'
    f'<div class="p13v-fig">{fig_select()}</div>'
    '<div class="p13v-pcap">ΔΔE‡ = 0.955 · ΔΔE_rxn + 2.143（组内 19 条，R² = 0.960，电子能）<br>'
    '计算能垒差而非实验 dr · 分组按 test / train，来源字段待核对 · 外部仅 5 条</div></div>\n'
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
