# -*- coding: utf-8 -*-
"""P07 专项视觉重构脚本：将 P07 升级为五列科研方法演进图谱（仅修改 P07 CSS 与 HTML）。

2026-12-13：读取 assets/literature/p7v2_lit01..04_*.png 与 p7v2_svgs.json，
仅替换 index2.html 中的 P07 CSS 块与 <section id="p07"> 块，保持纯 CRLF 与全稿其余 14 页零改动。
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
LIT = HERE / "assets" / "literature"

SVGS = json.loads((LIT / "p7v2_svgs.json").read_text(encoding="utf-8"))


def b64_png(name: str) -> str:
    return "data:image/png;base64," + base64.b64encode((LIT / name).read_bytes()).decode("ascii")


P7_CSS = """/* ---- P7 · 科研方法论总架构：五列科研方法演进图谱（图主文辅） ---- */
#p07 {background:#F5F8F7;padding:28px 64px 18px;gap:12px}
#p07 .page-head {flex:none}
#p07 .eyeline {font-size:18px;color:#08766E}
.p7v-h1 {font-size:52px !important;line-height:1.12 !important;color:#142F39;letter-spacing:-.025em !important;margin:4px 0 0 !important}
.p7v-sub {margin:6px 0 0;font-size:24px;color:#465F69;line-height:1.28;font-weight:500}
.p7v {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}

/* 五列等宽（约 346px，间距 16px），四行严格水平对齐：文献原图 / 待解决问题 / 自主创新 / 阶段产出 */
.p7v-grid {flex:1;min-height:0;display:grid;grid-auto-flow:column;grid-template-columns:repeat(5,minmax(0,1fr));grid-template-rows:minmax(0,264px) 44px minmax(0,1fr) 56px;column-gap:16px;row-gap:10px}

/* 行 1：深墨青模块标题栏 + 白色文献高清原图 + 图下引用 */
.p7v-lit {min-width:0;min-height:0;display:flex;flex-direction:column;background:#FFFFFF;border:1px solid #CBDDD9;border-radius:12px;overflow:hidden}
.p7v-hd {flex:none;display:flex;align-items:baseline;justify-content:space-between;gap:8px;background:#142F39;padding:8px 14px;color:#FFFFFF}
.p7v-hd .code {font:800 32px/1.05 Arial,'Segoe UI',sans-serif;letter-spacing:-.02em;color:#FFFFFF;white-space:nowrap}
.p7v-hd .cn {font-size:24px;font-weight:750;color:#C6EAE3;line-height:1.1;white-space:nowrap}
.p7v-fig {flex:1;min-height:0;background:#FFFFFF;padding:5px 6px 2px;display:flex;align-items:center;justify-content:center;overflow:hidden}
.p7v-fig img,.p7v-fig svg {display:block;width:100%;height:100%;object-fit:contain}
.p7v-ref {flex:none;padding:3px 6px 6px;font-size:15px;font-weight:650;color:#4B646F;text-align:center;line-height:1.2;border-top:1px solid #EDF3F2;background:#FAFDFC;white-space:nowrap;overflow:hidden}

/* 行 2：待解决问题（低饱和棕） */
.p7v-gap {min-width:0;display:flex;align-items:center;gap:6px;background:#FAF1EC;border:1px solid #E5CFC4;border-left:4px solid #A35D43;border-radius:0 10px 10px 0;padding:0 12px;white-space:nowrap;overflow:hidden}
.p7v-gap b {flex:none;font-size:20px;font-weight:800;color:#A35D43}
.p7v-gap span {font-size:21px;font-weight:750;color:#6E3824;line-height:1.15;white-space:nowrap}

/* 行 3：自主创新区（浅薄荷背景 + 标题 + 简短说明 + 科学 SVG 图示） */
.p7v-inn {min-width:0;min-height:0;display:flex;flex-direction:column;gap:5px;background:#E3F2EE;border:1px solid #B5D6CE;border-top:4px solid #08766E;border-radius:12px;padding:9px 10px 8px;overflow:hidden}
.p7v-it {flex:none;font-size:27px;font-weight:800;color:#142F39;line-height:1.16;letter-spacing:-.015em;text-align:center;white-space:nowrap}
.p7v-id {flex:none;font-size:20px;font-weight:600;color:#2A4954;line-height:1.25;text-align:center;white-space:nowrap}
.p7v-svg {flex:1;min-height:0;background:#FFFFFF;border:1px solid #CBDDD9;border-radius:9px;padding:4px;display:flex;align-items:center;justify-content:center;overflow:hidden}
.p7v-svg svg {display:block;width:100%;height:100%}

/* 行 4：阶段产出（横向箭链串联五列） */
.p7v-out {position:relative;min-width:0;display:flex;align-items:center;justify-content:center;text-align:center;background:#FFFFFF;border:1.5px solid #08766E;border-radius:11px;padding:0 10px}
.p7v-out span {font-size:24px;font-weight:800;color:#142F39;line-height:1.15;white-space:nowrap}
.p7v-out:not(.last)::after {content:"";position:absolute;right:-15px;top:50%;width:13px;height:2.5px;background:#08766E;z-index:3}
.p7v-out:not(.last)::before {content:"";position:absolute;right:-16px;top:50%;transform:translateY(-50%);border-left:8px solid #08766E;border-top:6px solid transparent;border-bottom:6px solid transparent;z-index:3}

/* 底部实验验证闭环（深墨青底 + 反馈闭环箭头） */
.p7v-loop {flex:none;display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:18px;background:#142F39;border-radius:12px;padding:10px 22px;color:#FFFFFF}
.p7v-loop .tag {font-size:20px;font-weight:800;padding:4px 12px;border-radius:7px;background:rgba(251,191,36,.16);color:#FCD34D;border:1px solid rgba(251,191,36,.5);white-space:nowrap}
.p7v-loop .chain {display:flex;align-items:center;justify-content:center;gap:12px;font-size:23px;font-weight:800;color:#FFFFFF;white-space:nowrap}
.p7v-loop .chain .goal {color:#9AE6D8}
.p7v-loop .chain i {font-style:normal;color:#5EEAD4;font-weight:800}
.p7v-loop .fb {display:flex;align-items:center;gap:8px;font-size:20px;font-weight:750;color:#B9E8DF;white-space:nowrap}
.p7v-loop .fb svg {flex:none;width:44px;height:28px;display:block}

#p07 .page-footer {padding-top:8px;border-top:1px solid #CBDDD9}
.p7v-foot {font-size:15.5px !important;color:#4B646F;line-height:1.25;white-space:nowrap}
"""

FEEDBACK_SVG = (
    '<svg viewBox="0 0 44 28" fill="none" aria-hidden="true">'
    '<defs><marker id="p7fb" markerWidth="7" markerHeight="7" refX="5.5" refY="3.5" orient="auto">'
    '<path d="M0 0.7L6.5 3.5L0 6.3Z" fill="#5EEAD4"/></marker></defs>'
    '<path d="M39 7 H41 A2 2 0 0 1 41 21 H9" stroke="#5EEAD4" stroke-width="2.4" stroke-linecap="round" marker-end="url(#p7fb)"/>'
    '<path d="M5 21 H3 A2 2 0 0 1 3 7 H35" stroke="#5EEAD4" stroke-width="2.4" stroke-linecap="round" stroke-dasharray="4 3"/>'
    '</svg>'
)

COLS = [
    {
        "code": "RPH-E",
        "cn": "文献提取",
        "lit_html": f'<img src="{b64_png("p7v2_lit01_openchemie_fig1.png")}" alt="Fan et al., JCIM 2024 Fig. 1">',
        "ref": "Fan et al., JCIM 2024 · Fig. 1",
        "gap": "数据可信与溯源",
        "it": "字段溯源 + 人机审计",
        "id": "递归检索绑定原文，人机复核入库",
        "svg": SVGS["e"],
        "out": "可信实验反应库",
        "last": False,
    },
    {
        "code": "RPH-P",
        "cn": "机理网络",
        "lit_html": f'<img src="{b64_png("p7v2_lit02_flower_fig1b.png")}" alt="Joung et al., Nature 2025 Fig. 1b">',
        "ref": "Joung et al., Nature 2025 · Fig. 1b",
        "gap": "竞争路径扩展",
        "it": "生成建议 + 守恒图文法",
        "id": "电子流提候选，图文法校验枚举",
        "svg": SVGS["p"],
        "out": "守恒竞争机理网",
        "last": False,
    },
    {
        "code": "RPH-C",
        "cn": "量化计算",
        "lit_html": f'<img src="{b64_png("p7v2_lit03_stuyver_fig1bd.png")}" alt="Stuyver et al., Sci. Data 2023 Fig. 1b,d">',
        "ref": "Stuyver et al., Sci. Data 2023 · Fig. 1",
        "gap": "复杂体系计算",
        "it": "构象分级 + 失败留存",
        "id": "构象系综逐级算，留存失败证据",
        "svg": SVGS["c"],
        "out": "构象 / TS / 热力学库",
        "last": False,
    },
    {
        "code": "RPH-F",
        "cn": "物理表征",
        "lit_html": f'<img src="{b64_png("p7v2_lit04_sigman_fig1.png")}" alt="Reid &amp; Sigman, Nature 2019 Fig. 1">',
        "ref": "Reid &amp; Sigman, Nature 2019 · Fig. 1",
        "gap": "全路径特征演化",
        "it": "全路径动态演化表征",
        "id": "沿 R→TS→P 统一提取键级电荷",
        "svg": SVGS["f"],
        "out": "基元步物理特征矩阵",
        "last": False,
    },
    {
        "code": "RPH-M",
        "cn": "残差建模",
        "lit_html": SVGS["lit05"],
        "ref": "Jorner et al., Chem. Sci. 2021 · Fig. 2d 重绘",
        "gap": "网络动力学归因",
        "it": "物理基线 + 残差动力学",
        "id": "物理基线叠 ML 残差，网络归因",
        "svg": SVGS["m"],
        "out": "产率预测与限产归因",
        "last": True,
    },
]

col_chunks = []
for c in COLS:
    last_cls = " last" if c["last"] else ""
    col_chunks.append(
        f'      <div class="p7v-lit"><div class="p7v-hd"><span class="code">{c["code"]}</span><span class="cn">{c["cn"]}</span></div>'
        f'<div class="p7v-fig">{c["lit_html"]}</div><div class="p7v-ref">{c["ref"]}</div></div>\n'
        f'      <div class="p7v-gap"><b>待解决：</b><span>{c["gap"]}</span></div>\n'
        f'      <div class="p7v-inn"><div class="p7v-it">{c["it"]}</div><div class="p7v-id">{c["id"]}</div>'
        f'<div class="p7v-svg">{c["svg"]}</div></div>\n'
        f'      <div class="p7v-out{last_cls}"><span>{c["out"]}</span></div>'
    )

P7_NOTES = (
    "这一页是整场汇报的科研方法论总图，讲方法演进与系统性科学贡献，不讲软件功能清单。"
    "我们立足五类前沿工作并在统一的基元反应框架下系统拓展："
    "（01 RPH-E）在 Fan et al., JCIM 2024 (DOI: 10.1021/acs.jcim.4c00572, Fig. 1) 多模态文献提取基础上，推进字段级原文证据溯源与人机闭环复核（图示为真实 ChemEx 审核记录 real_nitrone_001，DOI: 10.1039/b800840j，产率/dr 未报告处自动标黄）；"
    "（02 RPH-P）在 Joung et al., Nature 2025 (DOI: 10.1038/s41586-025-09426-9, Fig. 1b) 电子流生成机理基础上，以生成式候选建议结合确定性守恒图文法（77/77 规则校验通过）构建主反应 P1、区域异构 P2 与副反应/失活并存的竞争反应网络（FlowER 适配器目前仅在合成 SN2 上验证，SynKit 计划集成、当前共价重写后端为 RDKit）；"
    "（03 RPH-C）在 Stuyver et al., Sci. Data 2023 (DOI: 10.1038/s41597-023-01977-8, Fig. 1b,d) 简单体系量化数据集基础上，面向复杂底物建立 L4 构象系综 → L3 路径搜索 → DFT 优化/频率 → 高精度单点的分级计算漏斗，并完整保留失败与被取代计算证据（图示统计来自 [3+2] 10 反应实测批次 276 项资产：254 完成 / 16 失败 / 6 被取代；L4 快速采样与 L3 反向寻优已有实测，L2 多保真自动分流仍在重构，详细 benchmark 见 P10）；"
    "（04 RPH-F）在 Reid & Sigman, Nature 2019 (DOI: 10.1038/s41586-019-1384-z, Fig. 1) 静态分子物理描述符基础上，沿完整基元反应路径提取动态演化特征（图示曲线与数值均取自 row_003 真实 ωB97M-V/def2-TZVPP // B97-3c 计算结果：ΔE‡ = +20.5 kcal/mol，ΔErxn = −22.5 kcal/mol，O···C 距 4.00 → 2.07 → 1.45 Å，Mayer 键级 0.00 → 0.44 → 1.02，Mulliken 电荷 q(O) −0.58 → −0.43 → −0.29；多步反应同步涵盖中间体 I）；"
    "（05 RPH-M）在 Jorner et al., Chem. Sci. 2021 (DOI: 10.1039/D0SC04896H, Fig. 2d，因开放获取源分辨率所限采用忠实矢量重绘) DFT + QSRR 混合模型基础上，构建物理基线叠加残差校正（log k_i = log k_i^phys + f_θ(x_i)）并经竞争网络动力学传播输出产率预测与限产归因（三段耦合与残差动力学仍为待验证建模设计，宏观产率需结合动力学与副产物约束以防参数不可辨识）。"
    "各模块实测状态口径：RPH-E 试点已跑通；RPH-P 首批 11/19 自动编译就绪；RPH-C L4/L3 已有实测、L2 自动分流重构中；RPH-F 小批量试跑导出；RPH-M 为待验证建模设计；底部 Phorbol 关键五元环构筑为下一阶段湿实验验证目标，湿实验闭环尚未完成。"
)

P7_HTML = (
    '<section class="slide" id="p07" data-title="从前沿算法到真实合成：构建机制驱动的自动化科研闭环">\n'
    '  <header class="page-head"><div class="eyeline">科研方法论总架构</div>'
    '<h1 class="p7v-h1">从前沿算法到真实合成：构建机制驱动的自动化科研闭环</h1>'
    '<p class="p7v-sub">立足五类前沿研究，以基元反应框架打通从文献证据、竞争机理、分级量化到合成决策的科研闭环。</p></header>\n'
    '  <div class="page-body"><div class="p7v">\n'
    '    <div class="p7v-grid">\n'
    + "\n".join(col_chunks)
    + '\n    </div>\n'
    '    <div class="p7v-loop">'
    '<span class="tag">科学验证目标</span>'
    '<div class="chain"><span class="goal">Phorbol 关键五元环构筑：</span>机理预测 <i>→</i> 反应设计 <i>→</i> 湿实验验证 <i>→</i> 模型迭代</div>'
    f'<div class="fb">{FEEDBACK_SVG}<span>实验数据持续校准</span></div>'
    '</div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div class="p7v-foot">文献原图版权归各出版方与作者所有，完整 DOI、重绘说明与各模块状态口径见演讲备注</div><b>07/15</b></footer>\n'
    f'  <div class="notes">{P7_NOTES}</div>\n'
    '</section>'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF before patch"

# 精确锁定 P07 CSS 块（唯一匹配）
css_start_marker = "/* ---- P7 · "
css_end_marker = "/* ---- P6 · "
i1 = raw.index(css_start_marker)
i2 = raw.index(css_end_marker, i1)
assert raw.count(css_start_marker) == 1 and raw.count(css_end_marker) == 1

# 精确锁定 <section id="p07"> 块（唯一匹配）
sec_start_marker = '<section class="slide" id="p07"'
sec_end_marker = '<section class="slide" id="p08"'
j1 = raw.index(sec_start_marker)
j2 = raw.index(sec_end_marker, j1)
assert raw.count(sec_start_marker) == 1 and raw.count(sec_end_marker) == 1
# 保留紧接在 p08 之前的单个换行
sec_tail = raw[j1:j2]
assert sec_tail.rstrip().endswith("</section>")

css_crlf = P7_CSS.replace("\r\n", "\n").replace("\n", "\r\n")
html_crlf = (P7_HTML + "\n").replace("\r\n", "\n").replace("\n", "\r\n")

patched = raw[:i1] + css_crlf + raw[i2:j1] + html_crlf + raw[j2:]
assert "\n" not in patched.replace("\r\n", ""), "patched file must stay pure CRLF"
with open(HTML_PATH, "w", encoding="utf-8", newline="") as f:
    f.write(patched)
print(f"Patched index2.html OK: {len(raw)} -> {len(patched)} chars (pure CRLF)")
