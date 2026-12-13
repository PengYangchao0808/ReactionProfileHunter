# -*- coding: utf-8 -*-
"""P14 轻量视觉优化脚本（记录用，幂等：按唯一标记定位替换）。

保留三列等宽结构、蓝—青—深墨配色与原有三类示意图（仅按更大字号重排图内元素，不新增图形、不含任何性能数据）；
删除模块右上角层级标签与重复技术描述，合并底部三块合作说明为一条合作战略栏，核心结论改为深墨青结论栏。
仅替换 index2.html 中 P14 专属 CSS 块与 <section id="p14"> 块；全局 CSS、其他页面与运行时脚本零改动。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"


def wrap(inner: str, defs: str = "") -> str:
    d = f"<defs>{defs}</defs>" if defs else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 517 447" fill="none" font-family="{FONT}" '
            f'aria-hidden="true">{d}{inner}</svg>')


def t(x, y, s, size, fill, weight=750, anchor="middle", family=None):
    f = f' font-family="{family}"' if family else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}"{f}>{s}</text>')


def head(mid, color, size=14):
    h = size / 2
    return (f'<marker id="{mid}" markerWidth="{size}" markerHeight="{size}" refX="{size - 3:.1f}" refY="{h}" orient="auto" '
            f'markerUnits="userSpaceOnUse"><path d="M1 1.5L{size - 1} {h}L1 {size - 1.5}Z" fill="{color}"/></marker>')


# ---------------------------------------------------------------- 01 StereoFlow：沿用原图（基座 + SO(3) 约束 → StereoFlow；手性翻转 ✗ / 手性保真 ✓）
SVG_K1 = wrap(
    # 左：模型构成
    '<rect x="16" y="84" width="264" height="62" rx="12" fill="#e8effc" stroke="#9fb9e0" stroke-width="2"/>'
    + t(148, 122, "NVIDIA 流匹配基座", 25, "#1d4ed8")
    + '<rect x="16" y="160" width="264" height="62" rx="12" fill="#c7d8f6" stroke="#7ea1dd" stroke-width="2"/>'
    + t(148, 198, "+ SO(3) 手性约束", 26, "#1e3a8a")
    + '<line x1="148" y1="226" x2="148" y2="266" stroke="#1d4ed8" stroke-width="4" stroke-linecap="round" marker-end="url(#p14v-b)"/>'
    + '<rect x="16" y="280" width="264" height="62" rx="12" fill="#1d4ed8"/>'
    + t(148, 319, "StereoFlow", 28, "#ffffff", 800, "middle", "Arial,'Segoe UI',sans-serif")
    # 右上：手性翻转（骨架立体信息丢失）
    + '<g stroke="#1d3a46" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
    + '<path d="M326.8 98 L376 76 L425.2 98 L425.2 142 L376 164 L326.8 142 Z"/>'
    + '<path d="M425.2 98 L442 81.4"/><path d="M376 164 L376 197.6" stroke-dasharray="4 4"/>'
    + '<path d="M326.8 98 L310 81.4"/></g>'
    + '<circle cx="486" cy="120" r="22" fill="#fae7df" stroke="#d99a86" stroke-width="2.5"/>'
    + '<path d="M477.5 111.5 L494.5 128.5 M494.5 111.5 L477.5 128.5" stroke="#a54b36" stroke-width="3.6" stroke-linecap="round"/>'
    + t(376, 226, "手性翻转", 24, "#a54b36", 700)
    + '<line x1="306" y1="250" x2="466" y2="250" stroke="#dfe8ec" stroke-width="2" stroke-dasharray="5 5"/>'
    # 右下：手性保真（青色加粗立体键保留）
    + '<g stroke="#1d3a46" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
    + '<path d="M326.8 300 L376 278 L425.2 300 L425.2 344 L376 366 L326.8 344 Z"/>'
    + '<path d="M425.2 300 L442 283.4"/><path d="M376 366 L376 399.6" stroke-dasharray="4 4"/></g>'
    + '<path d="M326.8 300 L310 283.4" stroke="#07625b" stroke-width="4" stroke-linecap="round"/>'
    + '<circle cx="486" cy="322" r="22" fill="#dff2ec" stroke="#8ecabd" stroke-width="2.5"/>'
    + '<path d="M476.5 322 L482.5 328.5 L496 314.5" stroke="#07625b" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>'
    + t(376, 432, "手性保真", 24, "#07625b", 700),
    head("p14v-b", "#1d4ed8", 14),
)

# ---------------------------------------------------------------- 02 PES2TS：沿用原图（端点 + xTB 特征 → TS 初猜；盲搜轨迹跳过）
SVG_K2 = wrap(
    '<rect x="14" y="50" width="238" height="56" rx="12" fill="#e4f4f1" stroke="#9fd3c7" stroke-width="2"/>'
    + t(133, 87, "反应物 / 产物端点", 26, "#075c54")
    + '<rect x="14" y="128" width="238" height="56" rx="12" fill="#eef6f5" stroke="#b9d9d2" stroke-width="2"/>'
    + t(133, 165, "低成本 xTB 特征", 26, "#095d56")
    + '<path d="M40 312 C 74 280, 96 234, 138 250 C 180 266, 206 224, 250 234 C 272 239, 292 226, 310 230" fill="none" stroke="#94a3b8" stroke-width="3" stroke-dasharray="7 6" marker-end="url(#p14v-g)"/>'
    + t(150, 424, "盲搜轨迹（跳过）", 24, "#64748b", 700)
    + '<line x1="40" y1="380" x2="505" y2="380" stroke="#9db3b8" stroke-width="2.5"/>'
    + '<path d="M48 368 C 150 368, 215 184, 352 184 C 452 184, 452 372, 500 374" stroke="#0f766e" stroke-width="5" fill="none"/>'
    + '<circle cx="352" cy="184" r="26" fill="rgba(15,118,110,0.16)"/>'
    + '<circle cx="352" cy="184" r="13" fill="#0f766e"/>'
    + '<line x1="256" y1="156" x2="316" y2="176" stroke="#0f766e" stroke-width="4" stroke-linecap="round" marker-end="url(#p14v-t)"/>'
    + '<line x1="430" y1="134" x2="378" y2="163" stroke="#8ecabd" stroke-width="2.5"/>'
    + '<rect x="386" y="90" width="120" height="46" rx="23" fill="#e4f4f1" stroke="#8ecabd" stroke-width="2.5"/>'
    + t(446, 121, "★ TS 初猜", 26, "#075c54", 800)
    + t(440, 424, "反应坐标", 24, "#4a6570", 700),
    head("p14v-t", "#0f766e", 14) + head("p14v-g", "#94a3b8", 12),
)

# ---------------------------------------------------------------- 03 CCCP：沿用原架构图（Agent 调用 → 统一算子接口 → 采样 / TS / IRC 算子 ↔ 底层求解器）
SVG_K3 = wrap(
    '<rect x="60" y="34" width="397" height="62" rx="12" fill="#e9eef3" stroke="#b6c3cf" stroke-width="2"/>'
    + t(258.5, 73, "AI 模型 / Agent 调用", 27, "#0f172a", 800)
    + '<line x1="258.5" y1="128" x2="258.5" y2="108" stroke="#0f172a" stroke-width="3" marker-end="url(#p14v-ud)"/>'
    + '<line x1="258.5" y1="178" x2="258.5" y2="192" stroke="#0f172a" stroke-width="3" marker-end="url(#p14v-ud)"/>'
    + '<rect x="166" y="128" width="185" height="50" rx="25" fill="#f1f5f9" stroke="#64748b" stroke-width="2"/>'
    + t(258.5, 161, "统一算子接口", 26, "#334155")
    + '<rect x="19.5" y="204" width="150" height="66" rx="12" fill="#ffffff" stroke="#0f172a" stroke-width="2.4"/>'
    + t(94.5, 246, "采样算子", 27, "#0f172a", 800)
    + '<rect x="183.5" y="204" width="150" height="66" rx="12" fill="#ffffff" stroke="#0f172a" stroke-width="2.4"/>'
    + t(258.5, 246, "TS 算子", 27, "#0f172a", 800)
    + '<rect x="347.5" y="204" width="150" height="66" rx="12" fill="#ffffff" stroke="#0f172a" stroke-width="2.4"/>'
    + t(422.5, 246, "IRC 验真", 27, "#0f172a", 800)
    + '<line x1="249" y1="272" x2="249" y2="326" stroke="#0f172a" stroke-width="3" marker-end="url(#p14v-ud)"/>'
    + '<line x1="268" y1="326" x2="268" y2="272" stroke="#0f172a" stroke-width="3" marker-end="url(#p14v-ud)"/>'
    + '<rect x="10" y="334" width="497" height="62" rx="12" fill="#f1f5f9" stroke="#cbd5e1" stroke-width="2"/>'
    + t(258.5, 373, "xTB / ORCA / DFT 求解器（底层封装）", 25, "#334155", 800),
    head("p14v-ud", "#0f172a", 12),
)

CSS = """/* ---- P14 · 跨组协同：三大底层引擎三柱并列 + 合作战略栏 + 结论栏 ---- */
#p14 {padding:44px 76px 16px;gap:12px}
.p14v-h1 {font-size:56px !important;line-height:1.16 !important;margin:5px 0 0 !important}
.p14v {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}
.p14v-tri {flex:1;min-height:0;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.p14v-card {display:flex;flex-direction:column;min-width:0;min-height:0;background:#fff;border:1px solid var(--line);border-top:5px solid var(--c);border-radius:16px;padding:14px 20px 12px;overflow:hidden}
.p14v-card.k1 {--c:#1d4ed8}.p14v-card.k2 {--c:#0f766e}.p14v-card.k3 {--c:#0f172a}
.p14v-hd {flex:none;display:flex;align-items:center;gap:14px;height:50px}
.p14v-hd .num {flex:none;font:800 18px/1 Arial,sans-serif;color:#fff;background:var(--c);padding:7px 10px;border-radius:8px;letter-spacing:.05em}
.p14v-hd h3 {font:800 40px/1.1 Arial,'Segoe UI',sans-serif;color:var(--ink);letter-spacing:-.02em;white-space:nowrap}
.p14v-sub {flex:none;font-size:27px;font-weight:800;color:var(--c);line-height:1.3;margin:2px 0 10px;white-space:nowrap}
.p14v-fig {flex:1;min-height:0;display:flex;align-items:center;justify-content:center;background:#fbfdfd;border:1px solid #e3ecee;border-radius:12px;padding:8px}
.p14v-fig svg {display:block;width:100%;height:100%}
.p14v-core {flex:none;margin-top:10px;font-size:26px;font-weight:650;color:var(--ink);line-height:1.35;text-align:center;white-space:nowrap}
.p14v-feed {flex:none;margin-top:10px;padding-top:10px;border-top:1px solid #e8eff1;font-size:25px;font-weight:800;color:var(--teal-ink);line-height:1.3;text-align:center;white-space:nowrap}
.p14v-coop {flex:none;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;background:#f8fafc;border:1px solid #dfe8ec;border-radius:14px;padding:24px 20px 22px}
.p14v-coop>div {display:flex;flex-direction:column;gap:4px;min-width:0}
.p14v-coop b {font-size:29px;font-weight:800;color:var(--teal-ink);line-height:1.2;white-space:nowrap}
.p14v-coop span {font-size:24px;font-weight:600;color:var(--sub);line-height:1.3;white-space:nowrap}
.p14v-concl {flex:none;display:flex;align-items:center;justify-content:center;gap:18px;background:#142F39;border-radius:12px;padding:6px 20px;font-size:29px;line-height:1.1;font-weight:800;color:#fff;white-space:nowrap}
.p14v-concl i {font-style:normal;color:#5EEAD4}
"""

NOTES = (
    "这一页作为倒数第二页，只说明一件事：在保证 Phorbol 与 [3+2] 主线进度的同时，我们从真实化学问题中衍生出两项具有独立研究价值的 AI4Science 算法方向（StereoFlow、PES2TS），"
    "以及一套可长期复用的计算化学基础设施（CCCP）。三者定位不同，不要平级讲成三个 AI 模型：StereoFlow 是构象生成算法，服务 RPH-C L4 构象采样；PES2TS 是过渡态搜索算法，服务 RPH-C L3 过渡态搜索；"
    "CCCP 是独立的计算基础设施，同时承载 StereoFlow 与 PES2TS 的后续集成，支撑 RPH-C 全计算链路（与 ACP 设计文档《RPH_ACP_CCCP_Development_Boundaries_2026-12-05》§3.3“CCCP：独立计算与验证内核”的定位一致）。"
    "技术细节口头补充：StereoFlow 面向复杂分子改进英伟达流匹配构象生成基座并引入 SO(3) 手性约束，针对手性翻转痛点；图中“手性保真”是设计目标，目前没有 benchmark 证明零翻转，SO(3) 等变性本身也不保证全流程手性不变，不要讲成已验证结果。"
    "PES2TS 锁定预定成键原子，融合反应物/产物端点特征与低成本 xTB 势能面，把过渡态初猜提到目标附近以缩小搜索空间；具体命中率与加速比留给后续 benchmark。"
    "CCCP 把零散脚本抽象为原子化可复用算子，统一输入输出与物理验真门禁，底层封装 xTB / ORCA / DFT 求解器。"
    "合作分工（口头讲）：我方提供化学问题、物理数据与实验验证，郄博宇老师课题组提供生成模型架构与算法理论支持；StereoFlow 与 PES2TS 独立产出 AI4Science 方法学论文，CCCP 沉淀为开源算子库；"
    "这些工作不占 [3+2] / Phorbol 研发进度，成熟后经 CCCP 接口热插拔接入 RPH-C。PES2TS 与 StereoFlow（原 AvgFlow）均为 CCCP 子项目，目前是架构与试点设计方案。"
    "历史单 seed 的 43/49、0.824 属于 selection-exposed 历史口径，不作为成功率或加速比；本页不含任何性能指标。"
)

CARDS = [
    ("k1", "01", "StereoFlow", "保手性构象生成引擎", SVG_K1, "面向复杂分子的高效保手性构象系综生成。", "反哺 RPH-C L4｜构象采样"),
    ("k2", "02", "PES2TS", "势能面驱动的过渡态搜索", SVG_K2, "融合物理特征，缩小 TS 搜索空间。", "反哺 RPH-C L3｜过渡态搜索"),
    ("k3", "03", "CCCP", "标准化计算化学算子库", SVG_K3, "统一算子契约，实现计算能力的模块化复用。", "支撑 RPH-C 全计算链路"),
]
cards = "\n".join(
    f'      <div class="p14v-card {k}"><div class="p14v-hd"><span class="num">{n}</span><h3>{name}</h3></div>'
    f'<div class="p14v-sub">{sub}</div><div class="p14v-fig">{svg}</div>'
    f'<div class="p14v-core">{core}</div><div class="p14v-feed">{feed}</div></div>'
    for k, n, name, sub, svg, core, feed in CARDS)

HTML = (
    '<section class="slide" id="p14" data-title="跨组协同：共建 AI4Science 底层引擎">\n'
    '  <header class="page-head"><div class="eyeline">跨组合作 · 联合 郄博宇课题组</div><h1 class="p14v-h1">跨组协同：共建 AI4Science 底层引擎</h1></header>\n'
    '  <div class="page-body"><div class="p14v">\n'
    '    <div class="p14v-tri">\n'
    f'{cards}\n'
    '    </div>\n'
    '    <div class="p14v-coop"><div><b>优势互补</b><span>化学问题 × AI 算法</span></div>'
    '<div><b>独立产出</b><span>方法学论文 + 开源算子</span></div><div><b>主线反哺</b><span>成熟模块接入 RPH-C</span></div></div>\n'
    '    <div class="p14v-concl">独立算法创新 <i>→</i> 标准化计算算子 <i>→</i> 反哺全合成研究</div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div>PES2TS 与 StereoFlow（原 AvgFlow）均为 CCCP 子项目 · 架构与试点设计方案</div><b>14/15</b></footer>\n'
    f'  <div class="notes">{NOTES}</div>\n'
    '</section>\n'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF"

# ---- CSS：P14 专属块（含块前历史上遗留的单个 U+FEFF，一并清除）
css_a = raw.index("/* ---- P14 · ")
if raw[css_a - 1] == "\ufeff":
    css_a -= 1
css_b = raw.index("/* ---- P13 · ", css_a)
block = raw[css_a:css_b]
import re
sels = re.findall(r"^(\.[\w-]+|#\w+)", block.replace("\ufeff", ""), re.M)
assert all(s.startswith((".p14", "#p14")) for s in sels), sorted(set(sels))   # 仅 P14 专属规则
assert raw.count("/* ---- P14 · ") == 1

# ---- HTML：<section id="p14"> 块
h_a = raw.index('<section class="slide" id="p14"')
h_b = raw.index('<section class="slide closing dark" id="p15"', h_a)
assert raw.count('<section class="slide" id="p14"') == 1 and raw[h_a:h_b].rstrip().endswith("</section>")

patched = raw[:css_a] + CSS.replace("\n", "\r\n") + raw[css_b:h_a] + HTML.replace("\n", "\r\n") + raw[h_b:]
assert "\n" not in patched.replace("\r\n", "") and "\ufeff" not in patched
with open(HTML_PATH, "w", encoding="utf-8", newline="") as f:
    f.write(patched)
print(f"Patched index2.html: {len(raw)} -> {len(patched)} chars (pure CRLF, no U+FEFF)")
