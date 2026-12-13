import re, sys, io
from pathlib import Path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

p = Path(r'60_reports\presentations\20261211_phorbol\index2.html')
h = p.read_text(encoding='utf-8')

# ---------------- harvest real molecule SVGs from the current section ----------------
m = re.search(r'<section class="slide" id="p13"[\s\S]*?</section>', h)
old = m.group(0)
svgs = re.findall(r'<svg [\s\S]*?</svg>', old)
MOL_04A, MOL_04B = svgs[3], svgs[4]      # real_nitrone_001 substrate / product
MOL_L1, MOL_L2 = svgs[7], svgs[8]        # nitrone+ethene product, real_nitrone_001 product
MOL_PHORBOL = svgs[10]                   # phorbol 5/7/6/3 skeleton
notes = re.search(r'<div class="notes">[\s\S]*?</div>', old).group(0)

def rdkit_nested(svg, x, y, w, hgt):
    head = re.search(r"<svg[^>]*>", svg).group(0)
    w0 = int(re.search(r"width=['\"](\d+)", head).group(1))
    h0 = int(re.search(r"height=['\"](\d+)", head).group(1))
    body = svg[len(head):].replace("</svg>", "")
    body = re.sub(r"<rect[^>]*fill:#FBFAF7[^>]*>\s*</rect>", "", body)
    body = body.replace("stroke-width:2.2px", "stroke-width:2.6px")
    sc = min(w / w0, hgt / h0); nw, nh = w0 * sc, h0 * sc
    nx, ny = x + (w - nw) / 2, y + (hgt - nh) / 2
    return f'<svg x="{nx:.1f}" y="{ny:.1f}" width="{nw:.1f}" height="{nh:.1f}" viewBox="0 0 {w0} {h0}">{body}</svg>'

# ---------------- CSS ----------------
a = h.index("/* ---- P13 · 论文科学主线与数据拓展计划 ---- */")
b = h.index("/* progress bar */", a)
b2 = h.index("#p12 .stg.s2", b)  # old trailing p13 rules after @media print
css = '''/* ---- P13 · 论文科学主线：四卡闭环 + 左右镜像双漏斗 ---- */
.p13-h1 {font-size:50px}
.p13-sub {margin:10px 0 0;font-size:24px;color:#4B5563;line-height:1.34;font-weight:500}
.p13 {flex:1;min-height:0;display:flex;flex-direction:column;gap:14px}
.p13-stage {flex:0 0 292px;display:grid;grid-template-columns:repeat(4,1fr);gap:0;position:relative}
.p13-sc {position:relative;display:flex;flex-direction:column;background:#fff;border:1px solid var(--line);border-top:5px solid var(--c);border-radius:14px;padding:12px 16px 10px;min-width:0;overflow:hidden}
.p13-sc.a {--c:#2563eb}.p13-sc.b {--c:#0f766e}.p13-sc.c {--c:#3b5fa3}.p13-sc.d {--c:#b45309}
.p13-sc + .p13-sc {margin-left:34px}
.p13-sc + .p13-sc::before {content:"";position:absolute;left:-28px;top:50%;width:22px;height:2.6px;background:var(--teal-ink)}
.p13-sc + .p13-sc::after {content:"";position:absolute;left:-9px;top:50%;transform:translateY(-50%);border-left:9px solid var(--teal-ink);border-top:6px solid transparent;border-bottom:6px solid transparent}
.p13-hd {flex:none;display:flex;align-items:center;gap:9px;margin-bottom:4px}
.p13-hd .n {flex:none;font:750 15px/1 Arial,sans-serif;color:#fff;background:var(--c);padding:6px 10px;border-radius:7px;letter-spacing:.05em}
.p13-hd h3 {font-size:24px;font-weight:800;color:#111827;white-space:nowrap;line-height:1.2}
.p13-hd .tag {margin-left:auto;font-size:14px;font-weight:800;padding:4px 10px;border-radius:999px;white-space:nowrap;line-height:1.2}
.p13-hd .tag.done {background:#E4F3EF;color:#0F5C52;border:1px solid #B5DED5}
.p13-hd .tag.next {background:#FBF1E4;color:#9A4B0B;border:1px solid #EBD0A0}
.p13-fig {flex:none;height:94px;background:#FBFDFD;border:1px solid #e3ecee;border-radius:10px;padding:4px;margin-bottom:8px;display:flex;align-items:center;justify-content:center;overflow:hidden}
.p13-fig svg {display:block;width:100%;height:100%}
.p13-desc {font-size:19px;line-height:1.45;color:#334155}
.p13-desc b {color:#111827;font-weight:750}
.p13-loop {position:absolute;left:70px;right:70px;bottom:-14px;display:flex;align-items:center;justify-content:center}
.p13-loop span {position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:var(--bg);padding:0 14px;font-size:16.5px;font-weight:800;color:var(--teal-ink);white-space:nowrap}
.p13-low {flex:1;min-height:0;display:grid;grid-template-columns:1fr 1fr;gap:22px}
.p13-panel {display:grid;grid-template-rows:40px 1fr 48px;gap:10px;background:#fff;border:1px solid var(--line);border-radius:16px;padding:14px 22px;min-height:0;overflow:hidden}
.p13-panel .hd {display:flex;align-items:center;gap:12px}
.p13-panel .hd b {font-size:24.5px;font-weight:800;color:#0F5C52;line-height:1.2;white-space:nowrap}
.p13-panel .hd .pill {margin-left:auto;font-size:15.5px;font-weight:750;padding:4px 12px;border-radius:999px;white-space:nowrap;line-height:1.2}
.p13-panel.L .hd .pill {background:#EEF3FD;color:#1E40AF;border:1px solid #C7D7F5}
.p13-panel.R .hd .pill {background:#F3EEFF;color:#5B21B6;border:1px solid #DDD0FA}
/* left: KPI funnel + stacked bar */
.p13-kpis {display:grid;grid-template-columns:1fr 30px 1fr 30px 1fr 30px 1fr;align-items:stretch;flex:0 0 60%}
.p13-fn {display:flex;flex-direction:column;align-items:center;justify-content:center;border-radius:12px;background:#F3F6F8;border:1px solid #e2e8f0;padding:6px 4px;min-width:0}
.p13-fn b {font:750 42px/1.05 Arial,sans-serif;font-variant-numeric:tabular-nums;letter-spacing:-.02em;color:#334155}
.p13-fn span {font-size:17.5px;font-weight:700;color:#334155;margin-top:6px;white-space:nowrap}
.p13-fn.k2 b {color:#1d4ed8}.p13-fn.k3 b {color:#0f766e}
.p13-fn.k4 {background:#FDF7EE;border-color:#EBD0A0}.p13-fn.k4 b {color:#b45309}.p13-fn.k4 span {color:#7c3a08}
.p13-karr {display:flex;align-items:center;justify-content:center}
.p13-stack {flex:0 0 40%;display:flex;height:100%;border-radius:10px;overflow:hidden;min-height:0}
.p13-stack>div {display:flex;align-items:center;justify-content:center;font-size:19.5px;font-weight:800;color:#fff;white-space:nowrap}
/* right: three-tier inverted funnel + aligned molecules */
.p13-pyr {flex:1;min-height:0;display:grid;grid-template-columns:44% 56%;gap:18px}
.p13-pyr-l {position:relative;display:flex;align-items:center;justify-content:center}
.p13-pyr-l svg {width:100%;height:100%;display:block}
.p13-pyr-r {display:grid;grid-template-rows:repeat(3,1fr);min-height:0}
.p13-lv {display:grid;grid-template-columns:1fr auto;align-items:center;gap:12px;min-height:0;padding:4px 0}
.p13-lv + .p13-lv {border-top:1px dashed #e2e8f0}
.p13-lv .lb {font-size:18.5px;font-weight:800;color:#334155;line-height:1.25;white-space:nowrap}
.p13-lv.c .lb {color:#6D28D9}
.p13-lv .fig {height:100%;min-height:0;display:flex;align-items:center;justify-content:flex-end}
.p13-lv .fig svg {display:block;height:100%;width:auto;max-width:100%}
/* symmetric closing strips */
.p13-close {display:flex;align-items:center;gap:12px;border-radius:0 10px 10px 0;padding:0 18px;font-size:19.5px;color:#1F2937;line-height:1.3;white-space:nowrap}
.p13-close b.k {flex:none;font-size:17px;font-weight:800;padding:4px 10px;border-radius:7px;color:#fff;line-height:1.2}
.p13-close b.v {font-size:22px;font-weight:800}
.p13-panel.L .p13-close {background:#FDF3EA;border-left:4px solid #C2410C}
.p13-panel.L .p13-close b.k {background:#C2410C}.p13-panel.L .p13-close b.v {color:#9A3412}
.p13-panel.R .p13-close {background:#F3EEFF;border-left:4px solid #6D28D9}
.p13-panel.R .p13-close b.k {background:#6D28D9}.p13-panel.R .p13-close b.v {color:#5B21B6}
#p13 .take.take-badge {font-size:25.5px;color:#1F2937}
#p13 .take.take-badge .take-tag {font-size:21px}
.p13-foot {font-size:17px !important;line-height:1.3}
'''
h = h[:a] + css + h[b2:]

# ---------------- new concept figures ----------------
F0 = '''<svg viewBox="0 0 300 100" fill="none" aria-hidden="true">
<line x1="34" y1="82" x2="284" y2="82" stroke="#9db3b8" stroke-width="2"/><line x1="34" y1="82" x2="34" y2="12" stroke="#9db3b8" stroke-width="2"/>
<path d="M40 78 C 80 76, 110 62, 140 44 C 162 31, 180 26, 214 24" fill="none" stroke="#2563eb" stroke-width="3.2" stroke-linecap="round"/>
<g fill="#2563eb"><circle cx="52" cy="77" r="4"/><circle cx="80" cy="73" r="4"/><circle cx="108" cy="64" r="4"/><circle cx="136" cy="48" r="4"/><circle cx="166" cy="33" r="4"/><circle cx="196" cy="27" r="4"/><circle cx="224" cy="23" r="4"/></g>
<text x="118" y="98" font-size="12" font-weight="700" fill="#475569" text-anchor="middle">反应坐标</text>
<text x="272" y="18" font-size="13" font-weight="800" fill="#2563eb" text-anchor="end">机制曲线</text>
</svg>'''
F1 = '''<svg viewBox="0 0 300 100" fill="none" aria-hidden="true">
<rect x="28" y="22" width="112" height="60" rx="9" fill="#E6F5F1" stroke="#0f766e" stroke-width="1.8" stroke-dasharray="6 4"/>
<g fill="#0f766e"><circle cx="48" cy="42" r="4"/><circle cx="72" cy="56" r="4"/><circle cx="94" cy="38" r="4"/><circle cx="118" cy="62" r="4"/><circle cx="128" cy="44" r="4"/><circle cx="60" cy="70" r="4"/></g>
<g fill="#6d28d9"><circle cx="176" cy="34" r="5"/><circle cx="208" cy="58" r="5"/><circle cx="236" cy="30" r="5"/><circle cx="262" cy="66" r="5"/><circle cx="190" cy="74" r="5"/><circle cx="250" cy="46" r="5"/></g>
<path d="M146 54 H166" stroke="#0f766e" stroke-width="2.6" marker-end="url(#p13a1)"/>
<defs><marker id="p13a1" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0 1L8 4.5L0 8Z" fill="#0f766e"/></marker></defs>
<text x="84" y="98" font-size="12" font-weight="800" fill="#0f766e" text-anchor="middle">已知空间</text>
<text x="220" y="98" font-size="12" font-weight="800" fill="#6d28d9" text-anchor="middle">未知空间点簇</text>
</svg>'''
F2 = '''<svg viewBox="0 0 300 100" fill="none" aria-hidden="true">
<line x1="30" y1="80" x2="282" y2="80" stroke="#9db3b8" stroke-width="2"/>
<path d="M40 76 C 84 74, 110 50, 136 38 C 156 29, 170 30, 196 46 C 220 60, 244 66, 276 68" fill="none" stroke="#3b5fa3" stroke-width="3.2" stroke-linecap="round"/>
<path d="M40 72 C 84 70, 110 44, 136 30 C 156 20, 170 22, 196 38 C 220 54, 244 60, 276 62 L276 74 C 244 72, 220 66, 196 54 C 170 38, 156 38, 136 46 C 110 56, 84 78, 40 80 Z" fill="#3b5fa3" fill-opacity=".2"/>
<line x1="160" y1="26" x2="160" y2="42" stroke="#b45309" stroke-width="2.4"/><line x1="150" y1="26" x2="170" y2="26" stroke="#b45309" stroke-width="2.4"/><line x1="150" y1="42" x2="170" y2="42" stroke="#b45309" stroke-width="2.4"/>
<text x="178" y="36" font-size="13" font-weight="800" fill="#b45309">±σ</text>
<text x="118" y="98" font-size="12" font-weight="700" fill="#475569" text-anchor="middle">预测</text>
<text x="262" y="18" font-size="13" font-weight="800" fill="#3b5fa3" text-anchor="end">产率 · dr</text>
</svg>'''
F4 = f'''<svg viewBox="0 0 300 100" fill="none" aria-hidden="true">
<rect x="6" y="6" width="132" height="88" rx="8" fill="#fff" stroke="#e3ecee"/>{rdkit_nested(MOL_04A, 6, 6, 132, 88)}
<path d="M146 50 H170" stroke="#b45309" stroke-width="3" marker-end="url(#p13a4)"/>
<defs><marker id="p13a4" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0 1L8 4.5L0 8Z" fill="#b45309"/></marker></defs>
<rect x="178" y="6" width="116" height="88" rx="8" fill="#fff" stroke="#e3ecee"/>{rdkit_nested(MOL_04B, 178, 6, 116, 88)}
</svg>'''
LOOP = '''<svg viewBox="0 0 1600 18" preserveAspectRatio="none" fill="none" aria-hidden="true"><path d="M1590 2 V9 H20 Q10 9 10 16" stroke="#0f766e" stroke-width="2.4" stroke-dasharray="9 6"/><path d="M4 10 L10 18 L16 10 Z" fill="#0f766e"/></svg>'''
# three-tier inverted funnel with scarcity gradient arrow on the left
FUNNEL = '''<svg viewBox="0 0 330 230" fill="none" aria-hidden="true">
<defs><marker id="p13scar" markerWidth="9" markerHeight="9" refX="4.5" refY="2" orient="auto"><path d="M1 8L4.5 1L8 8Z" fill="#6d28d9"/></marker>
<linearGradient id="p13sg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#94a3b8"/><stop offset="1" stop-color="#6d28d9"/></linearGradient></defs>
<line x1="16" y1="22" x2="16" y2="196" stroke="url(#p13sg)" stroke-width="3" marker-end="url(#p13scar)"/>
<text x="9" y="112" font-size="13" font-weight="800" fill="#5b21b6" transform="rotate(-90 9 112)" text-anchor="middle">稀缺度 ↑</text>
<polygon points="52,10 326,10 282,76 96,76" fill="#E6F5F1" stroke="#0f766e" stroke-width="2"/>
<polygon points="96,86 282,86 246,152 132,152" fill="#EEF3FD" stroke="#2563eb" stroke-width="2"/>
<polygon points="132,162 246,162 218,222 160,222" fill="#F3EEFF" stroke="#6d28d9" stroke-width="2.6"/>
<text x="189" y="49" font-size="15" font-weight="800" fill="#0f5c52" text-anchor="middle">① 广义硝酮 [3+2]</text>
<text x="189" y="125" font-size="15" font-weight="800" fill="#1e40af" text-anchor="middle">② 分子内 5–6 元</text>
<text x="189" y="198" font-size="15" font-weight="800" fill="#5b21b6" text-anchor="middle">③ 7–11 元</text>
</svg>'''
RING = '''<svg viewBox="0 0 110 70" fill="none" aria-hidden="true"><polygon points="55,8 84,20 96,46 76,62 34,62 14,46 26,20" fill="#F3EEFF" stroke="#6d28d9" stroke-width="2.6" stroke-linejoin="round"/><text x="55" y="42" font-size="13" font-weight="800" fill="#5b21b6" text-anchor="middle">7–11</text></svg>'''

def card(cls, n, title, tag, tagcls, fig, desc):
    return f'''      <div class="p13-sc {cls}"><div class="p13-hd"><span class="n">{n}</span><h3>{title}</h3><span class="tag {tagcls}">{tag}</span></div>
        <div class="p13-fig">{fig}</div>
        <div class="p13-desc">{desc}</div></div>'''

new = '''<section class="slide" id="p13" data-title="从已知 [3+2] 反应规律到未知化学空间的预测与验证">
  <header class="page-head"><div class="eyeline">全局脉络 · 论文科学主线与下一阶段计划</div><h1 class="p13-h1">从已知 [3+2] 反应规律到未知化学空间的预测与验证</h1><p class="p13-sub">以机制驱动模型突破经验反应空间的限制，指导复杂分子合成中的未知环化反应</p></header>
  <div class="page-body"><div class="p13">
    <div class="p13-stage">
''' + card('a', '01', '阐释反应规律', '已跑通', 'done', F0, '由 ERDF 与四维特征揭示已知 [3+2] 的<b>活化、成环与选择性</b>规律。') \
    + card('b', '02', '拓展化学空间', '下一阶段', 'next', F1, '围绕未报道的<b>中环、多环与复杂底物</b>，设计高价值候选反应。') \
    + card('c', '03', '预测反应可行性', '下一阶段', 'next', F2, '用 RPH-M 输出未知反应的<b>产率、dr、竞争路径</b>及外推不确定度。') \
    + card('d', '04', '实验验证闭环', '下一阶段', 'next', F4, '优选高价值靶点开展<b>湿实验验证</b>，结果回流迭代数据库与模型。') + '''      <div class="p13-loop">''' + LOOP + '''<span>实验数据回流 · 闭环迭代</span></div>
    </div>

    <div class="p13-low">
      <div class="p13-panel L">
        <div class="hd"><b>研究基础 · [3+2] 文献与反应库</b><span class="pill">1964–2026 递归检索</span></div>
        <div class="p13-body" style="display:flex;flex-direction:column;gap:12px;min-height:0">
          <div class="p13-kpis">
            <div class="p13-fn"><b>9,928</b><span>候选文献</span></div><div class="p13-karr"><svg width="26" height="16" viewBox="0 0 26 16" fill="none"><path d="M2 8 H20" stroke="#64748b" stroke-width="2.4" stroke-linecap="round"/><path d="M18 2 L26 8 L18 14 Z" fill="#64748b"/></svg></div>
            <div class="p13-fn k2"><b>578</b><span>精选 DOI</span></div><div class="p13-karr"><svg width="26" height="16" viewBox="0 0 26 16" fill="none"><path d="M2 8 H20" stroke="#64748b" stroke-width="2.4" stroke-linecap="round"/><path d="M18 2 L26 8 L18 14 Z" fill="#64748b"/></svg></div>
            <div class="p13-fn k3"><b>93</b><span>归档全文</span></div><div class="p13-karr"><svg width="26" height="16" viewBox="0 0 26 16" fill="none"><path d="M2 8 H20" stroke="#64748b" stroke-width="2.4" stroke-linecap="round"/><path d="M18 2 L26 8 L18 14 Z" fill="#64748b"/></svg></div>
            <div class="p13-fn k4"><b>50</b><span>首批精标</span></div>
          </div>
          <div class="p13-stack">
            <div style="width:45.2%;background:#0f766e">方法学 42</div>
            <div style="width:22.6%;background:#2563eb">全合成 21</div>
            <div style="width:22.6%;background:#3b5fa3">综述 21</div>
            <div style="width:9.6%;background:#b45309">机理 9</div>
          </div>
        </div>
        <div class="p13-close"><b class="k">规模潜力</b><b class="v">2,000–3,000 条</b>预计可提取反应，支撑大规模物理建模</div>
      </div>

      <div class="p13-panel R">
        <div class="hd"><b>科学价值 · 复杂中环空间稀缺性</b><span class="pill">常规杂环 → 复杂中环</span></div>
        <div class="p13-pyr">
          <div class="p13-pyr-l">''' + FUNNEL + '''</div>
          <div class="p13-pyr-r">
            <div class="p13-lv a"><span class="lb">广义杂环</span><div class="fig">''' + MOL_L1 + '''</div></div>
            <div class="p13-lv b"><span class="lb">5–6 元并环</span><div class="fig">''' + MOL_L2 + '''</div></div>
            <div class="p13-lv c"><span class="lb" style="color:#5B21B6">Phorbol 5/7/6/3</span><div class="fig">''' + MOL_PHORBOL + '''</div></div>
          </div>
        </div>
        <div class="p13-close"><b class="k">攻坚靶点</b><b class="v">7–11 元中环与 Phorbol 骨架</b>文献稀缺，凸显物理外推价值</div>
      </div>
    </div>
    <div class="take take-badge"><span class="take-tag">核心结论</span><span class="take-txt">从已知反应中提炼<em class="hl-good">可迁移的物理规律</em>，<em class="hl-ml tight-r">预测并发现</em>未知的复杂环化反应。</span></div>
  </div></div>
  <footer class="page-footer"><div class="p13-foot">参考文献：Kawamura et al., <i>Nature</i> 2016（Phorbol 骨架） · real_nitrone_001：DOI 10.1039/b800840j</div><b>13/15</b></footer>
  ''' + notes + '''
</section>'''
h = h[:m.start()] + new + h[m.end():]
p.write_text(h, encoding='utf-8'); print("ok", len(old), "->", len(new))
