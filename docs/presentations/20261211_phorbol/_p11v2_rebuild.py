# -*- coding: utf-8 -*-
"""P11 专项排版优化脚本（记录用，幂等：按唯一标记定位替换）。

不改四列布局、科学内容、特征定义与配色；只做四件事：
  1) 统一网格：左右边距 64px、四列 433px、列间距 20px，四卡标题 / 图域 / 特征标签 / 来源严格对齐；
  2) 四张图差异化重排（统一的是图域尺寸，不是缩放方式）：
       F1 两种 FMO 电子需求模式改为上下排列并放大（示意重绘，保持原能级关系与定义）；
       F2 去掉两个内框：上为真实 TS 构象簇原图（J. Phys. Chem. Lett. 2024, Fig. 4d）+ RPH-C L4 实测构象数，
          下为构象权重示意（明确标注“示意，非实测布居”——归档中只有系综规模与最低能构象，没有逐构象布居）；
       F3 保留 RSC Adv. 2020 原图，另加 22px 中文图例（保持原文物理量定义：电子能，不改写成自由能）；
       F4 依据 JACS 2012 原文数值重绘为更高的矢量能垒图（21.0 / 23.2 / 24.5 kcal/mol；差 2.2 / 3.5；96 : 3）。
  3) 边框精简：只保留外卡细边框与顶部彩色识别线；图域无内框，特征标签为浅色无边框底块，来源改为分隔线 + 文字；
  4) 字号：模块标题 31px、特征标签 26px、图内核心标注 22–26px、来源 20px。
仅替换 index2.html 中 P11 专属 CSS 块与 <section id="p11"> 块。

用法：python _p11v2_rebuild.py [图域高度H]      （H 由实测图域高度给出，默认 513）
"""
from __future__ import annotations

import base64
import io
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from PIL import Image

HERE = Path(__file__).resolve().parent
HTML_PATH = HERE / "index2.html"
LIT = HERE / "assets" / "literature"
W = 401                                   # 卡片内宽 = 433 − 2×15 − 2（边框）
H = int(sys.argv[1]) if len(sys.argv) > 1 else 513

INK, MUTE = "#142F39", "#54707A"
NAVY, NAVY_D = "#235984", "#1b4569"       # F1 nitrone
BLUE, BLUE_D = "#3b5fa3", "#2c4a85"       # F2
TEAL, TEAL_D = "#0d8278", "#095d56"       # F3
AMBER, AMBER_D = "#b45309", "#8a3f08"     # F4
ORANGE = "#b45309"                        # F1 dipolarophile
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"
NUM = "Arial,'Segoe UI',sans-serif"


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def t(x, y, s, size=22, fill=INK, weight=700, anchor="start", family=None):
    f = f' font-family="{family}"' if family else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}"{f}>{esc(s)}</text>')


def rect(x, y, w, h, fill="#fff", stroke="none", rx=6, sw=2.4):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'


def ln(x1, y1, x2, y2, stroke=INK, sw=2, dash=None, cap="round"):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="{cap}"{d}/>'


def head(mid, color, size=14):
    h = size / 2
    return (f'<marker id="{mid}" markerWidth="{size}" markerHeight="{size}" refX="{size - 3:.1f}" refY="{h}" orient="auto" '
            f'markerUnits="userSpaceOnUse"><path d="M1 1.5L{size - 1} {h}L1 {size - 1.5}Z" fill="{color}"/></marker>')


def wrap(inner, defs=""):
    d = f"<defs>{defs}</defs>" if defs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" fill="none" font-family="{FONT}" aria-hidden="true">{d}{inner}</svg>'


# ====================================================================== F1：两种 FMO 电子需求模式（上下排列，示意）
def fig_f1():
    mid_y = H / 2
    pa_bot, pb_top = mid_y - 6, mid_y + 10
    s = [t(W / 2, 22, "交叉 HOMO–LUMO 匹配决定区域选择性", 21, INK, 800, "middle")]
    panels = [
        # (title, note, base)  —— base 为面板顶边
        ("a) 缺电子烯烃", "正常电子需求", 40),
        ("b) 富电子烯烃", "反向电子需求", int(pb_top) + 6),
    ]
    for title, note, base in panels:
        s.append(t(42, base + 26, title, 23, INK, 800))
        s.append(t(W - 8, base + 26, note, 22, MUTE, 700, "end"))
        axis_bot = base + 196
        s.append(ln(22, axis_bot, 22, base + 44, "#9db3b8", 2.2))
        s.append(f'<path d="M22 {base + 36} L17 {base + 48} L27 {base + 48} Z" fill="#9db3b8"/>')
        s.append(t(22, base + 28, "E", 22, MUTE, 800, "middle", NUM))
    # ---- a) 缺电子烯烃：nitrone HOMO → dipolarophile LUMO
    a = panels[0][2]
    for (cx, cy, lab, col) in [(114, a + 68, "LUMO", NAVY), (114, a + 156, "HOMO", NAVY),
                               (298, a + 78, "LUMO", ORANGE), (298, a + 180, "HOMO", ORANGE)]:
        s.append(rect(cx - 62, cy - 15, 124, 30, "#fff", col, 6, 2.6) + t(cx, cy + 8, lab, 22, col, 800, "middle", NUM))
    s.append(f'<path d="M180 {a + 152} C 206 {a + 148}, 208 {a + 80}, 232 {a + 78}" stroke="{TEAL}" stroke-width="4" marker-end="url(#p11-a1)"/>')
    s.append(t(196, a + 118, "ΔE", 24, TEAL, 800, "end", NUM))
    s.append(t(114, a + 196, "nitrone", 22, MUTE, 700, "middle", NUM))
    s.append(t(298, a + 220, "dipolarophile", 22, MUTE, 700, "middle", NUM))
    # ---- b) 富电子烯烃：dipolarophile HOMO → nitrone LUMO
    b = panels[1][2]
    for (cx, cy, lab, col) in [(114, b + 62, "LUMO", NAVY), (114, b + 150, "HOMO", NAVY),
                               (298, b + 50, "LUMO", ORANGE), (298, b + 136, "HOMO", ORANGE)]:
        s.append(rect(cx - 62, cy - 15, 124, 30, "#fff", col, 6, 2.6) + t(cx, cy + 8, lab, 22, col, 800, "middle", NUM))
    s.append(f'<path d="M232 {b + 134} C 206 {b + 130}, 208 {b + 64}, 180 {b + 62}" stroke="{BLUE}" stroke-width="4" marker-end="url(#p11-a2)"/>')
    s.append(t(196, b + 102, "ΔE", 24, BLUE, 800, "end", NUM))
    s.append(t(114, b + 190, "nitrone", 22, MUTE, 700, "middle", NUM))
    s.append(t(298, b + 176, "dipolarophile", 22, MUTE, 700, "middle", NUM))
    s.append(ln(14, mid_y - 14, W - 14, mid_y - 14, "#e3ecee", 1.5, "5 5"))
    s.append(t(W / 2, H - 12, "示意：能级为定性关系，非定量", 20, MUTE, 700, "middle"))
    return wrap("".join(s), head("p11-a1", TEAL, 14) + head("p11-a2", BLUE, 14))


# ====================================================================== F2：真实构象簇原图（上）+ L4 实测规模 + 权重示意（下）
def fig_f2():
    im = Image.open(LIT / "tsens_figure4.jpg").crop((0, 606, 664, 883))      # 原文 Fig. 4 面板 d（up / down cluster）
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    ih = round(W * im.size[1] / im.size[0])
    s = [t(W / 2, 22, "真实 TS 构象簇（down / up cluster）", 22, BLUE_D, 800, "middle"),
         f'<image x="0" y="28" width="{W}" height="{ih}" preserveAspectRatio="xMidYMid meet" href="{uri}"/>']
    y = 28 + ih + 24
    s.append(f'<circle cx="58" cy="{y - 7}" r="8" fill="#E88BB5"/>' + t(74, y, "up cluster", 22, INK, 700, "start", NUM))
    s.append(f'<circle cx="216" cy="{y - 7}" r="8" fill="#D9822B"/>' + t(232, y, "down cluster", 22, INK, 700, "start", NUM))
    y1 = y + 38
    s.append(t(W / 2, y1, "RPH-C L4 实测：2,272 个构象", 24, BLUE_D, 800, "middle"))
    s.append(t(W / 2, y1 + 32, "CREST / GFN2-xTB · real_nitrone_001", 20, MUTE, 700, "middle"))
    ct = y1 + 66
    s.append(t(W / 2, ct, "构象权重分布（示意，非实测布居）", 22, INK, 800, "middle"))
    base = ct + 124
    s.append(ln(56, base, 384, base, "#9db3b8", 2.2))
    s.append(ln(56, base, 56, ct + 18, "#9db3b8", 2.2))
    s.append(f'<path d="M56 {ct + 10} L51 {ct + 22} L61 {ct + 22} Z" fill="#9db3b8"/>')
    s.append(t(40, ct + 44, "w", 22, MUTE, 800, "middle", "Times New Roman,serif"))
    for i, (hgt, op) in enumerate([(38, 0.50), (58, 0.78), (79, 1.0), (32, 0.35)]):
        cx = 120 + i * 68
        s.append(f'<rect x="{cx - 22}" y="{base - hgt}" width="44" height="{hgt}" rx="5" fill="{BLUE_D if op == 1 else BLUE}" opacity="{op}"/>')
        s.append(t(cx, base + 22, f"c{i + 1}", 20, MUTE, 700, "middle", NUM))
    s.append(t(324, base - 79 - 10, "最低能", 20, BLUE_D, 800, "middle"))
    s.append(t(W / 2, H - 9, "多构象共同贡献，非仅看最低能", 22, INK, 800, "middle"))
    return wrap("".join(s))


# ====================================================================== F3：RSC Adv. 2020 原图 + 中文图例（保持原文物理量定义：电子能）
def fig_f3():
    uri = "data:image/jpeg;base64," + base64.b64encode((LIT / "dist_fig1.jpg").read_bytes()).decode("ascii")
    ih = round(W * 624 / 727)
    s = [f'<image x="0" y="0" width="{W}" height="{ih}" preserveAspectRatio="xMidYMid meet" href="{uri}"/>']
    y = ih + 30
    items = [("亲偶极体畸变能", "#2E9BD6"), ("硝酮畸变能", "#C01010"), ("相互作用能", "#2438C8"), ("活化能", "#8A5A00")]
    for i, (lab, col) in enumerate(items):
        x = 16 + (i % 2) * 198
        yy = y + (i // 2) * 38
        s.append(rect(x, yy - 18, 26, 20, col, "none", 4, 0) + t(x + 38, yy, lab, 22, INK, 750))
    y2 = y + 2 * 38 + 22
    s.append(ln(14, y2 - 32, W - 14, y2 - 32, "#e3ecee", 1.5))
    s.append(t(W / 2, y2 + 2, "畸变–相互作用能分解 · 原文能量为电子能", 20, MUTE, 700, "middle"))
    s.append(t(W / 2, y2 + 28, "RSC Adv. 2020 原图（Fig. 1）", 20, MUTE, 700, "middle"))
    return wrap("".join(s))


# ====================================================================== F4：竞争路径能垒（JACS 2012 原文数值，矢量重绘）
def fig_f4():
    base, top = 384.0, 64.0
    ey = lambda g: base - g * (base - top) / 27.0
    y4, y6, y5 = ey(21.0), ey(23.2), ey(24.5)
    x4, x6, x5 = 196, 236, 276
    yp4, yp6, yp5 = base - 29, base - 38, base - 50          # 产物能级为示意（原文只给出三支能垒）
    s = [ln(56, base, 395, base, "#9db3b8", 2.2), ln(56, base, 56, 56, "#9db3b8", 2.2),
         f'<path d="M56 48 L51 60 L61 60 Z" fill="#9db3b8"/>',
         f'<text x="26" y="219" font-size="22" fill="{MUTE}" font-weight="700" text-anchor="middle" font-family="{NUM}" transform="rotate(-90 26 219)">G (kcal/mol) · M06-2X</text>',
         ln(62, base, 80, base, INK, 4),
         t(62, base + 24, "nitrone 3", 22, INK, 800, "start", NUM),
         t(300, base + 24, "反应坐标", 22, MUTE, 700, "middle"),
         f'<path d="M80 {base} C 140 {base}, 152 {y4}, {x4} {y4} C 240 {y4}, 250 {yp4}, 306 {yp4} L 334 {yp4}" stroke="{TEAL}" stroke-width="4.2"/>',
         f'<path d="M80 {base} C 150 {base}, 186 {y6}, {x6} {y6} C 286 {y6}, 292 {yp6}, 340 {yp6} L 364 {yp6}" stroke="{BLUE}" stroke-width="3.4" stroke-dasharray="9 6"/>',
         f'<path d="M80 {base} C 160 {base}, 216 {y5}, {x5} {y5} C 322 {y5}, 328 {yp5}, 368 {yp5} L 394 {yp5}" stroke="#6d28d9" stroke-width="3.4" stroke-dasharray="2.5 6"/>']
    for x, y, col in ((x4, y4, TEAL), (x6, y6, BLUE), (x5, y5, "#6d28d9")):
        s.append(f'<circle cx="{x}" cy="{y:.1f}" r="8.5" fill="{col}" stroke="#fff" stroke-width="2.6"/>')
        s.append(ln(x, y, 350, y, col, 1.4, "2 5"))
    s.append(t(62, 62, "TS-5 · 24.5", 23, "#6d28d9", 800, "start", NUM))
    s.append(t(62, 95, "TS-6 · 23.2", 23, BLUE, 800, "start", NUM))
    s.append(t(62, 128, "TS-4 · 21.0", 23, TEAL, 800, "start", NUM))
    # 右侧能垒差括号（原文：TS-4 较 TS-6 低 2.2、较 TS-5 低 3.5 kcal/mol）
    s.append(ln(376, y6, 376, y4, AMBER, 2.6) + ln(370, y6, 382, y6, AMBER, 2.6) + ln(370, y4, 382, y4, AMBER, 2.6))
    s.append(t(366, (y6 + y4) / 2 + 8, "2.2", 24, AMBER, 800, "end", NUM))
    s.append(ln(392, y5, 392, y4, AMBER, 2.6) + ln(386, y5, 398, y5, AMBER, 2.6) + ln(386, y4, 398, y4, AMBER, 2.6))
    s.append(t(386, y5 - 8, "3.5", 24, AMBER, 800, "end", NUM))
    # 产物图例
    ly = base + 55
    for x, col, lab in ((26, TEAL, "→ 4（主）"), (196, BLUE, "→ 6"), (300, "#6d28d9", "→ 5")):
        s.append(f'<circle cx="{x + 6}" cy="{ly - 7}" r="8" fill="{col}"/>' + t(x + 22, ly, lab, 22, INK, 800, "start", NUM))
    s.append(t(W / 2, ly + 31, "主路径能垒最低 2.2 kcal/mol", 22, INK, 800, "middle"))
    s.append(t(W / 2, ly + 62, "主副路径分流比约 96 : 3", 22, INK, 800, "middle"))
    return wrap("".join(s))


# ====================================================================== CSS / HTML
CSS = """/* ---- P11 · RPH-F：四维物理特征 · 等宽等高四栏（标题 / 图域 / 2×2 特征 / 来源） ---- */
#p11 {padding:28px 64px 20px;gap:12px}
.p11-h1 {font-size:54px !important;margin:6px 0 0 !important}
.p11-sub {margin:8px 0 0;font-size:24px;color:#4B5563;line-height:1.34;font-weight:500}
.p11 {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}
.p11-quads {flex:1;min-height:0;display:grid;grid-template-columns:repeat(4,433px);gap:20px;justify-content:center}
.p11-qcard {display:flex;flex-direction:column;min-width:0;min-height:0;background:#fff;border:1px solid var(--line);border-top:6px solid var(--c);border-radius:16px;padding:14px 15px 12px;overflow:hidden}
.p11-qcard.f1 {--c:#235984;--soft:#EDF3F9;--deep:#1b4569}
.p11-qcard.f2 {--c:#3b5fa3;--soft:#EDF1F9;--deep:#2c4a85}
.p11-qcard.f3 {--c:#0d8278;--soft:#E6F5F2;--deep:#095d56}
.p11-qcard.f4 {--c:#b45309;--soft:#FBF1E4;--deep:#8a3f08}
.p11-qhead {flex:none;display:flex;align-items:center;gap:12px;height:52px}
.p11-qhead .fc {flex:none;font:750 20px/1 Arial,sans-serif;padding:8px 13px;border-radius:9px;background:var(--c);color:#fff;letter-spacing:.05em}
.p11-qhead h3 {font-size:31px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p11-qfig {flex:1;min-height:0;display:flex;align-items:center;justify-content:center;margin-top:4px;background:#FBFCFC;border-radius:10px;overflow:hidden}
.p11-qfig svg {display:block;width:100%;height:100%;min-height:0}
.p11-kw {flex:none;display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px}
.p11-kw span {display:flex;align-items:center;justify-content:center;min-width:0;height:46px;padding:0 6px;background:var(--soft);border-radius:9px;font-size:26px;font-weight:750;line-height:1;color:var(--deep);white-space:nowrap;overflow:hidden}
.p11-src {flex:none;display:flex;align-items:baseline;gap:8px;min-width:0;margin-top:8px;padding-top:8px;border-top:1px solid var(--line);white-space:nowrap;overflow:hidden}
.p11-src .sl {flex:none;font-size:20px;font-weight:800;color:var(--deep)}
.p11-src .sc {min-width:0;font-size:20px;font-weight:750;color:#1F2937;line-height:1.3}

/* 底部通栏：模块接口单行链路图 */
.p11-flow {display:flex;align-items:center;gap:12px;min-width:0;white-space:nowrap}
.p11-flow b {font-weight:800;color:#1F2937}
.p11-flow i {font-style:normal;font-weight:800;color:var(--teal-ink)}
#p11 .take.take-badge {font-size:25px;color:#1F2937}
#p11 .take.take-badge .take-tag {font-size:21px}
#p11 .page-footer {padding-right:92px}
.p11-foot {font-size:15px !important;line-height:1.3;white-space:nowrap;overflow:hidden}
"""

CARDS = [
    ("f1", "F1", "电子与局部化学", fig_f1, ["FMO 能隙", "局部电荷", "位点键级", "局部极化"], "RPH-C · L2 单点波函数分析"),
    ("f2", "F2", "构象与预组织", fig_f2, ["构象权重", "空间接近", "系综平均", "TS 预组织"], "RPH-C · L4 构象系综统计"),
    ("f3", "F3", "能垒与 TS 几何", fig_f3, ["活化能垒", "自由能变", "畸变作用", "成键异步"], "RPH-C · L3/L2 验真 TS 与单点"),
    ("f4", "F4", "竞争路径分流", fig_f4, ["平行能垒差", "通道排序", "区域选择", "立体偏好"], "RPH-P 网络 + RPH-C 多路径"),
]
cards = "\n".join(
    f'      <div class="p11-qcard {k}"><div class="p11-qhead"><span class="fc">{fc}</span><h3>{title}</h3></div>\n'
    f'        <div class="p11-qfig">{fig()}</div>\n'
    f'        <div class="p11-kw">' + "".join(f"<span>{x}</span>" for x in kws) + '</div>\n'
    f'        <div class="p11-src"><span class="sl">来源</span><span class="sc">{src}</span></div>\n'
    f'      </div>'
    for k, fc, title, fig, kws, src in CARDS)

NOTES = (
    "这一页把 F1 到 F4 讲成 ERDF 的物理信息来源，而不是四组描述符。F1 用交叉 HOMO–LUMO 说明硝酮与缺电子或富电子烯烃的前线轨道匹配如何决定区域选择性，原图来自 Nat. Prod. Rep. 2025 的综述，"
    "RSC 不开放下载，这张示意图是按原文概念重绘的（上下两幅分别对应正常与反向电子需求），能级只表示定性关系，不是定量结果。"
    "F2 上半部分是 JPCL 2024 的真实过渡态构象簇原图（Fig. 4d，up / down cluster），说明构象筛选对选择性预测的影响；图中“RPH-C L4 实测：2,272 个构象”取自 [3+2] 批次归档里 real_nitrone_001 底物的 CREST / GFN2-xTB 构象搜索记录（qc_asset.v1.json，n_conformers = 2272；产物为 1570），归档只保留了最低能构象及其几何，逐构象能量与布居没有入库，"
    "所以下方的权重柱状图是示意（已标注“非实测布居”），不要当作实测分布来讲；它强调的是低能构象不等于最高通量，通量是布居与速率的乘积，并且要区分反应物构象与过渡态构象。"
    "F3 用 RSC Adv. 2020 的原图：畸变–相互作用能分解把活化能拆成硝酮与亲偶极体的畸变能加相互作用能，图中能量是电子能，不要说成自由能；中文图例按原文定义标注。"
    "F4 的三条路径能垒 21.0、23.2、24.5 kcal/mol 我从 Krenske 与 Houk 等 JACS 2012 的原文逐句核实过，M06-2X 气相，参考态是 nitrone 3，主路径较 TS-6 低 2.2、较 TS-5 低 3.5 kcal/mol，对应 50 摄氏度动力学控制下 4 比 6 比 5 等于 96 比 3 比 0；曲线形状与产物能级只是示意，原文图中 23.4 是消旋化路径的能垒，不属于这三条环加成路径。"
    "请如实说明实现状态：RPH-M 现在只有 B0 到 B3 的产率基线，B3 是本征特征加条件残差 Ridge，sigmoid 活化效率和 QC 基线残差校正属于路线图的 M2 和 M3，还没有实现；RPH-F 只做描述符提取，不做拟合；没有独立实验信息约束的通道效率只能叫有效隐变量，不能说通过分离产率唯一反演了各基元反应速率。"
)

HTML = (
    '<section class="slide" id="p11" data-title="面向基元步骤的四维物理特征引擎">\n'
    '  <header class="page-head"><div class="eyeline">模块 04　RPH-F（物理特征提炼）</div><h1 class="p11-h1">面向基元步骤的四维物理特征引擎</h1>'
    '<p class="p11-sub">直接从上游量化资产与竞争网络提取四维可解释特征，零黑箱拟合。</p></header>\n'
    '  <div class="page-body"><div class="p11">\n'
    '    <div class="p11-quads">\n'
    f'{cards}\n'
    '    </div>\n'
    '    <div class="take take-badge"><span class="take-tag">模块接口</span><div class="take-txt"><div class="p11-flow"><b>上游 RPH-P / RPH-C 资产</b><i>→</i>'
    '<em class="hl-good">F1–F4 四维物理特征矩阵</em><i>→</i><b>下游 RPH-M 产率与选择性建模</b></div></div></div>\n'
    '  </div></div>\n'
    '  <footer class="page-footer"><div class="p11-foot">文献原图版权归各出版方与作者所有，仅用于学术汇报 · F1 示意重绘自 <i>Nat. Prod. Rep.</i> 2025 · F2 原图 <i>J. Phys. Chem. Lett.</i> 2024 · F3 原图 <i>RSC Adv.</i> 2020 · F4 数值取自 <i>JACS</i> 2012, 134, 12010</div><b>11/15</b></footer>\n'
    f'  <div class="notes">{NOTES}</div>\n'
    '</section>\n'
)

with open(HTML_PATH, "r", encoding="utf-8", newline="") as f:
    raw = f.read()
assert "\r\n" in raw and "\n" not in raw.replace("\r\n", ""), "index2.html must be pure CRLF"

css_a = raw.index("/* ---- P11 · ")
css_b = raw.index("/* ---- P10 · ", css_a)
import re
sels = re.findall(r"^(\.[\w-]+|#\w+)", raw[css_a:css_b], re.M)
assert all(s.startswith((".p11", "#p11")) for s in sels), sorted(set(sels))
assert raw.count("/* ---- P11 · ") == 1
h_a = raw.index('<section class="slide" id="p11"')
h_b = raw.index('<section class="slide" id="p12"', h_a)
assert raw.count('<section class="slide" id="p11"') == 1 and raw[h_a:h_b].rstrip().endswith("</section>")

patched = raw[:css_a] + CSS.replace("\n", "\r\n") + raw[css_b:h_a] + HTML.replace("\n", "\r\n") + raw[h_b:]
assert "\n" not in patched.replace("\r\n", "") and "\ufeff" not in patched
with open(HTML_PATH, "w", encoding="utf-8", newline="") as f:
    f.write(patched)
print(f"Patched index2.html (H={H}): {len(raw)} -> {len(patched)} chars (pure CRLF)")
