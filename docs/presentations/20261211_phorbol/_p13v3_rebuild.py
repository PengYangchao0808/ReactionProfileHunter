# -*- coding: utf-8 -*-
"""P13 专项视觉减法脚本（记录用，幂等：按唯一标记定位替换）：把 P13 收敛为
上层「四科学目标图主文辅」+ 下层「文献研究基础大数字 / 从已知化学空间走向复杂环系」+ 底部单一深墨青阶段栏。
仅替换 index2.html 中 P13 专属 CSS 块与 <section id="p13"> 块；其余页面、全局 CSS、运行时脚本零改动。
依赖：_p13v3_extract.py → p13v3_figure_data.json；_p13v3_figs.py → p13v3_svgs.json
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
D = json.loads((LIT / "p13v3_figure_data.json").read_text(encoding="utf-8"))

lit = D["lit"]
g = lit["groups"]
n = lit["archived"]
pct = lambda k: f"{100 * g[k] / n:.1f}%"

CSS = """/* ---- P13 · 论文科学主线与下一阶段计划：上层四科学目标 + 下层研究基础/科学价值 + 底部阶段重点 ---- */
#p13 {padding:28px 76px 20px;gap:12px}
.p13v-h1 {font-size:56px !important;line-height:1.16 !important;margin:2px 0 0 !important}
.p13v-sub {margin:4px 0 0;font-size:26px;color:var(--sub);line-height:1.36;font-weight:500}
.p13v {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}

/* 上层：四张科学目标卡（标题 + 大图 + 一句说明） */
.p13v-stage {flex:none;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));column-gap:18px}
.p13v-sc {position:relative;display:flex;flex-direction:column;min-width:0;background:#fff;border:1px solid var(--line);border-top:5px solid var(--c);border-radius:14px;padding:8px 12px}
.p13v-sc.a {--c:#2563eb}.p13v-sc.b {--c:#0f766e}.p13v-sc.c {--c:#3b5fa3}.p13v-sc.d {--c:#d97706}
.p13v-sc + .p13v-sc::before {content:"";position:absolute;left:-15px;top:50%;width:11px;height:2.6px;background:var(--teal-ink)}
.p13v-sc + .p13v-sc::after {content:"";position:absolute;left:-6px;top:50%;transform:translateY(-50%);border-left:8px solid var(--teal-ink);border-top:5.5px solid transparent;border-bottom:5.5px solid transparent}
.p13v-hd {flex:none;display:flex;align-items:center;gap:10px;height:40px}
.p13v-hd .n {flex:none;font:800 18px/1 Arial,sans-serif;color:#fff;background:var(--c);padding:6px 9px;border-radius:7px;letter-spacing:.04em}
.p13v-hd h3 {font-size:31px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p13v-fig {flex:none;height:210px;margin:8px 0 6px;background:#FBFDFD;border:1px solid #E3ECEE;border-radius:9px;overflow:hidden}
.p13v-fig svg {display:block;width:100%;height:100%}
.p13v-cap {flex:none;margin:0;font-size:25px;font-weight:750;color:#1F2937;line-height:1.3;text-align:center;white-space:nowrap}

/* 单条实验反馈箭头：卡片 04 底部 → 卡片 01 底部（卡片中心 = 12.5% / 87.5%） */
.p13v-fb {flex:none;position:relative;height:28px;margin:-2px 0}
.p13v-fb i {position:absolute;display:block}
.p13v-fb .ln {left:12.5%;right:12.5%;top:19px;height:0;border-top:2.6px solid var(--teal-ink)}
.p13v-fb .st {right:calc(12.5% - 1.3px);top:0;width:2.6px;height:20px;background:var(--teal-ink)}
.p13v-fb .hd {left:calc(12.5% - 1px);top:14px;width:0;height:0;border-top:6px solid transparent;border-bottom:6px solid transparent;border-right:10px solid var(--teal-ink)}
.p13v-fb span {position:absolute;left:50%;top:19px;transform:translate(-50%,-50%);background:var(--bg);border:1px solid #bfe2db;border-radius:999px;padding:3px 20px;font-size:22px;font-weight:800;color:var(--teal-ink);white-space:nowrap;line-height:1.2}

/* 下层：左 45% 文献研究基础（大数字）+ 右 55% 科学价值 */
.p13v-low {flex:1;min-height:0;display:grid;grid-template-columns:45fr 55fr;column-gap:16px}
.p13v-panel {min-width:0;min-height:0;display:flex;flex-direction:column;gap:10px;background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 16px;overflow:hidden}
.p13v-panel .hd {flex:none;display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.p13v-panel .hd h2 {margin:0;font-size:31px;font-weight:800;color:var(--teal-ink);line-height:1.2;white-space:nowrap}
.p13v-panel .hd span {font-size:18px;color:var(--mute);font-weight:650;white-space:nowrap}
.p13v-kpis {flex:1;min-height:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.p13v-kpis .k {display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;background:#F3F6F8;border:1px solid #E2E8F0;border-radius:12px;min-width:0}
.p13v-kpis b {font:800 52px/1.05 Arial,sans-serif;font-variant-numeric:tabular-nums;letter-spacing:-.02em;color:var(--ink);white-space:nowrap}
.p13v-kpis .k:nth-child(2) b {color:#1d4ed8}.p13v-kpis .k:nth-child(3) b {color:#0f766e}.p13v-kpis .k:nth-child(4) b {color:#b45309}
.p13v-kpis span {font-size:23px;font-weight:750;color:#334155;line-height:1.2;white-space:nowrap}
.p13v-stack-lb {flex:none;font-size:22px;font-weight:800;color:var(--ink);line-height:1.2}
.p13v-stack {flex:none;display:flex;height:48px;border-radius:9px;overflow:hidden;border:1px solid #d9e2e5}
.p13v-stack>div {display:flex;align-items:center;justify-content:center;gap:6px;font-size:22px;font-weight:800;color:#fff;white-space:nowrap;overflow:hidden}
.p13v-stack b {font:800 26px/1 Arial,sans-serif}
.p13v-stack>div.sm {font-size:20px;gap:4px}
.p13v-stack>div.sm b {font-size:22px}
.p13v-est {flex:none;display:flex;align-items:center;gap:18px;background:#FDF7EA;border:1.5px dashed #E4B98A;border-radius:10px;padding:8px 18px}
.p13v-est b {font:800 56px/1.05 Arial,sans-serif;color:#9A4B0B;white-space:nowrap;letter-spacing:-.02em}
.p13v-est b i {font-style:normal;font-size:28px;margin-left:6px;font-family:var(--font-sans)}
.p13v-est span {display:block;font-size:24px;font-weight:750;color:var(--ink);line-height:1.25}
.p13v-est em {display:block;font-style:normal;font-size:20px;font-weight:800;color:#9A4B0B;line-height:1.25}
.p13v-value {flex:1;min-height:0;display:flex;align-items:center;justify-content:center}
.p13v-value svg {display:block;width:100%;height:100%}

/* 底部：单一深墨青阶段栏 */
.p13v-next {flex:none;display:flex;align-items:center;gap:12px;background:#142F39;border-radius:12px;padding:10px 20px;color:#fff;white-space:nowrap}
.p13v-next .tag {font-size:22px;font-weight:800;padding:4px 14px;border-radius:8px;background:rgba(251,191,36,.16);color:#FCD34D;border:1px solid rgba(251,191,36,.5)}
.p13v-next .lb {font-size:20px;font-weight:750;color:#9AE6D8;padding:3px 10px;border:1px solid #2E5A63;border-radius:7px}
.p13v-next b {font-size:27px;font-weight:800;color:#fff}
.p13v-next b.goal {color:#FCD34D}
.p13v-next i {font-style:normal;font-size:27px;font-weight:800;color:#5EEAD4}
"""

CARDS = [
    ("a", "01", "阐释反应规律", "profiles", "提炼可迁移的物理规律"),
    ("b", "02", "拓展化学空间", "space", "设计文献未报道的候选反应"),
    ("c", "03", "预测反应可行性", "parity", "预测可行性、产率与选择性"),
    ("d", "04", "实验验证闭环", "loop", "真实合成验证与模型校准"),
]
cards = "\n".join(
    f'      <div class="p13v-sc {cls}"><div class="p13v-hd"><span class="n">{num}</span><h3>{title}</h3></div>'
    f'<div class="p13v-fig">{SVGS[fig]}</div><p class="p13v-cap">{cap}</p></div>'
    for cls, num, title, fig, cap in CARDS)

STACK = [
    ("method", "#0F766E", "方法学与底物拓展", "全合成与复杂骨架"),
    ("total_synthesis", "#2563EB", "全合成", None),
    ("review", "#3B5FA3", "综述与专著", None),
    ("mechanism", "#B45309", "机理", "机理与动力学"),
]
stack = "".join(
    f'<div class="{"sm" if 100 * g[k] / n < 12 else ""}" style="width:{pct(k)};background:{col}">{lab} <b>{g[k]}</b></div>'
    for k, col, lab, _ in STACK)

NOTES = (
    "这一页回答三件事：要解决什么科学问题、已经积累了什么研究基础、为什么值得继续做；数据库和自动化程序只是手段，核心视觉叙事是“丰富的已知反应数据 → 可迁移的物理化学规律 → 稀缺化学空间中的反应发现”。"
    "上层是论文科学主线。01 阐释反应规律：图为 [3+2] 实测批次中 8 条几何来源无缺陷反应的能垒与反应能（r2SCAN-3c//B97-3c，气相电子能；ΔE‡ 13.6–39.5、ΔE_rxn −29.2 ~ −9.5 kcal/mol；"
    "row039、row051、row_003、row_006、row_032、row_034、row_035、row_036；R/TS/P 三点为实测值，曲线为示意连线；row_013 与 row_027 因高级别单点不在最终验真 TS 几何上而剔除），深色曲线为 real_nitrone_001（row_003）。"
    "02 拓展化学空间：四个产物均为数据集真实提取记录（反应编号 1、10、29、3），右侧“文献未报道”是设计目标而不是已有结果。"
    "03 预测反应可行性：图为 7 条验真反应的 xTB（L3）与 DFT（L2）能垒对照，MAD 0.72 kcal/mol、最大偏差 1.84 kcal/mol（row_013、row_027、row_035 因几何来源缺陷剔除）；这只说明低级别 TS 搜索得到的能垒可以迁移到 DFT，不是对产率或选择性的预测精度，RPH-M 的产率与选择性预测仍是待验证的建模设计。"
    "04 实验验证闭环：real_nitrone_001 是首批验证对象，湿实验与数据回流尚未开展。"
    f"下层左侧统计口径（LitScout V0.5，2026-12-08 检索，30_literature/pipeline/summary.csv，共 {lit['summary_rows']:,} 条评分记录）：doi 去重（小写）后 {lit['unique_doi']:,} 个唯一 DOI；status==CONFIRMED 共 {lit['confirmed_rows']} 行、去重后 {lit['confirmed_unique_doi']} 个候选 DOI，其中综述 18 篇，递归深度 0/1/2 约 198/191/196，年份 1964–2026。"
    f"人工建库 {n} 篇一文一档（30_literature/nitrone_3+2/MANIFEST.csv，2026-12-09）：方法学 {g['method']}、全合成 {g['total_synthesis']}、综述 {g['review']}、机理 {g['mechanism']}；优先级 S 29 / A 51 / B 13；全文 13 篇（PDF 8 + JATS XML 5）、摘要 66、仅元数据 14。"
    "提取反应记录 50 行、19 对独立结构（40_data/datasets/[3+2]dataset-20261130.xlsx，12 组 LORO）。2,000–3,000 条是早期检索汇总的规模估算，尚未入库，不是实际计数。之前口头提到的 224 条候选在当前任何数据里都对不上，不要再引用；候选池尚未完成全库 DOI 去重与逐篇结构审核，确认候选到建库归档之间仍有大量待全文获取与复核的条目。"
    "下层右侧的倒金字塔是定性示意，层宽不代表实际文献数量：[3+2] 本征形成的是五元 N,O 杂环，我们统计的是分子内环化额外构筑的全碳环大小，需要原子映射识别；定量版口径为新增全碳环大小（无 / 3–4 / 5–6 / 7–8 / 9–11+）× 骨架拓扑（单环 / 稠合 / 桥环 / 螺环 / 多环）× 底物复杂度 × 实验信息完整度，待结构化提取完成后替换为真实定量分布。"
    "右侧结构说明：上方是已实测的方法验证例 real_nitrone_001（底物 → 分子内 [3+2] → 稠合多环产物；青色虚线是 RPH-P 编译给出的两条新形成键，紫色是目标五元 N,O 杂环）；右下是项目既有的 Phorbol 5/7/6/3 骨架（RDKit 结构，环系经脚本复核为 3/5/6/7，骨架参考 Kawamura et al., Nature 2016），紫色为 A 环（五元）、青色为 B 环（七元）。"
    "需要如实说明：Phorbol 关键环化前体的结构在工作区中尚无 ChemDraw、SVG 或 SMILES 素材，因此本页没有绘制“前体 → Phorbol 骨架”的反应式，只标注“关键环化前体结构设计中”；待前体结构确定后补入，不要用示意结构代替。"
    "底部是阶段判断：RPH 核心链路基本跑通，下一阶段投入高质量反应数据拓展，科学目标是未知环化反应发现。预测与湿实验验证均为下一阶段工作，尚未完成。"
)

HTML = (
    '<section class="slide" id="p13" data-title="从已知反应规律到未知环化反应的发现">\n'
    '  <header class="page-head"><div class="eyeline">论文科学主线与下一阶段计划</div>'
    '<h1 class="p13v-h1">从已知反应规律到未知环化反应的发现</h1>'
    '<p class="p13v-sub">机制驱动 · 化学空间拓展 · 实验闭环</p></header>\n'
    '  <div class="page-body"><div class="p13v">\n'
    '    <div class="p13v-stage">\n'
    f'{cards}\n'
    '    </div>\n'
    '    <div class="p13v-fb"><i class="ln"></i><i class="st"></i><i class="hd"></i><span>实验反馈 · 数据扩充 · 模型校准</span></div>\n'
    '    <div class="p13v-low">\n'
    '      <div class="p13v-panel"><div class="hd"><h2>硝酮 [3+2]｜文献研究基础</h2><span>检索统计 2026.12.08–12.09</span></div>\n'
    '        <div class="p13v-kpis">'
    f'<div class="k"><b>{lit["unique_doi"]:,}</b><span>唯一 DOI 评分</span></div>'
    f'<div class="k"><b>{lit["confirmed_unique_doi"]}</b><span>确认候选 DOI</span></div>'
    f'<div class="k"><b>{n}</b><span>已归档文献</span></div>'
    '<div class="k"><b>50</b><span>已提取反应</span></div></div>\n'
    '        <div class="p13v-stack-lb">已归档文献构成</div>\n'
    f'        <div class="p13v-stack">{stack}</div>\n'
    '        <div class="p13v-est"><b>2,000–3,000<i>条</i></b><div><span>预计可提取反应记录</span><em>规模估算，尚未入库</em></div></div>\n'
    '      </div>\n'
    '      <div class="p13v-panel"><div class="hd"><h2>从已知化学空间走向复杂环系</h2><span>Phorbol 关键环化攻坚目标</span></div>'
    f'<div class="p13v-value">{SVGS["value"]}</div></div>\n'
    '    </div>\n'
    '    <div class="p13v-next"><span class="tag">下一阶段科研重点</span><span class="lb">当前阶段</span><b>RPH 核心链路基本跑通</b><i>→</i>'
    '<span class="lb">下一阶段</span><b>高质量反应数据拓展</b><i>→</i><span class="lb">科学目标</span><b class="goal">未知环化反应发现</b></div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div>统计口径、数据来源与结构出处见演讲备注　·　预测与湿实验验证为下一阶段工作，尚未完成</div><b>13/15</b></footer>\n'
    f'  <div class="notes">{NOTES}</div>\n'
    '</section>\n'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF"

# ---- CSS：P13 专属块（唯一标记，位于 P14 规则之后、P12 块之前）
css_a = raw.index("/* ---- P13 · ")
css_b = raw.index("/* ---- P12 · ", css_a)
block = raw[css_a:css_b]
# 安全断言：被替换块内只允许出现 .p13- 规则与注释
import re
sels = re.findall(r"^(\.[\w-]+|#\w+)", block, re.M)
assert all(s.startswith((".p13", "#p13")) for s in sels), sorted(set(sels))   # 仅 P13 专属规则
assert raw.count("/* ---- P13 · ") == 1

# ---- HTML：<section id="p13"> 块
h_a = raw.index('<section class="slide" id="p13"')
h_b = raw.index('<section class="slide" id="p14"', h_a)
assert raw.count('<section class="slide" id="p13"') == 1 and raw[h_a:h_b].rstrip().endswith("</section>")

patched = raw[:css_a] + CSS.replace("\n", "\r\n") + raw[css_b:h_a] + HTML.replace("\n", "\r\n") + raw[h_b:]
assert "\n" not in patched.replace("\r\n", "")
with open(HTML_PATH, "w", encoding="utf-8", newline="") as f:
    f.write(patched)
print(f"Patched index2.html: {len(raw)} -> {len(patched)} chars (pure CRLF)")
