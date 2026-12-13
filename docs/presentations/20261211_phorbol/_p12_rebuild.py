"""P12 重构补丁（记录用，不可重复执行）：2026-12-13 已对 P7、P11 改后的 index2.html 应用一次。

把 P12（RPH-M 分步建模）的三张 SVG 示意图重绘（文字零压线、四周留白 ≥12 单位），
三段“为什么选它”压成一行“选型逻辑”，“全页焦点”→“强物理先验”，删“物理主力层”，
锁参面板右上角改为总产率耦合公式。脚本按应用前的行内容断言旧结构，在新版文件上会直接断言失败；
要再改 P12 请直接编辑 index2.html。
"""
"""One-shot patch (2026-12-13): rebuild P12 (RPH-M 分步建模) in index2.html.

重绘三张 SVG 示意图（文字零压线、四周留白 ≥12 单位），三段“为什么选它”压成一行，
“全页焦点”→“强物理先验”，删“物理主力层”，锁参面板右上角改为总产率耦合公式。
按应用前的行内容断言，不可重复执行。
"""
import math, os, shutil

HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'
T = os.path.join(os.environ['TEMP'], 'p7_figs')


def n(v):
    s = f'{v:.2f}'.rstrip('0').rstrip('.')
    return '0' if s in ('', '-0') else s


# ---------------------------------------------------------------- Stage 1: 3 → 2 → 1 网络 + Sigmoid 门控
def stage1():
    ins = [('F1–F2', 51), ('碱/氧化剂', 77), ('温度', 103)]
    hid = [61, 93]
    o = []
    o.append('<defs><marker id="p12-a1" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0 1L7 4L0 7Z" fill="#2563eb"/></marker></defs>')
    o.append('<text x="13" y="26" font-size="10" font-weight="800" fill="#1d4ed8">输入</text>')
    for label, cy in ins:
        o.append(f'<text x="70" y="{n(cy + 4)}" font-size="11" font-weight="700" fill="#1e293b" text-anchor="end">{label}</text>')
    wires = ''.join(f'<path d="M84 {cy} L133 {hy}"/>' for _, cy in ins for hy in hid)
    o.append(f'<g stroke="#2563eb" stroke-width="1.5" opacity=".55" fill="none">{wires}</g>')
    for _, cy in ins:
        o.append(f'<circle cx="78" cy="{cy}" r="6" fill="#2563eb"/>')
    o.append('<g stroke="#2563eb" stroke-width="1.5" opacity=".55" fill="none"><path d="M147 61 L189 77"/><path d="M147 93 L189 77"/></g>')
    for hy in hid:
        o.append(f'<circle cx="140" cy="{hy}" r="7" fill="#fff" stroke="#2563eb" stroke-width="2.4"/>')
    o.append('<circle cx="196" cy="77" r="7" fill="#fff" stroke="#2563eb" stroke-width="2.4"/>')
    o.append('<path d="M203 77 H216" fill="none" stroke="#2563eb" stroke-width="2" marker-end="url(#p12-a1)"/>')
    o.append('<text x="256" y="24" font-size="10.5" font-weight="800" fill="#1d4ed8" text-anchor="middle">Sigmoid 门控</text>')
    o.append('<rect x="223" y="32" width="66" height="90" rx="8" fill="#fff" stroke="#2563eb" stroke-width="1.6"/>')
    o.append('<line x1="241.5" y1="40" x2="241.5" y2="113" stroke="#9db3b8" stroke-width="1.2"/>')
    o.append('<line x1="241.5" y1="113" x2="285" y2="113" stroke="#9db3b8" stroke-width="1.2"/>')
    o.append('<text x="236.5" y="47.5" font-size="9" font-weight="800" fill="#1d4ed8" text-anchor="end">1</text>')
    o.append('<text x="236.5" y="115.5" font-size="9" font-weight="800" fill="#1d4ed8" text-anchor="end">0</text>')
    o.append('<path d="M243.5 111 C 255.5 111, 259.5 50, 283.5 48" fill="none" stroke="#2563eb" stroke-width="2.6" stroke-linecap="round"/>')
    o.append('<text x="256" y="138" font-size="10.5" font-weight="800" fill="#1d4ed8" text-anchor="middle">η<tspan dy="3" font-size="7.5">1</tspan><tspan dy="-3"> ∈ (0,1)</tspan></text>')
    return o


# ---------------------------------------------------------------- Stage 2: QM 基线 + GPR 残差
def stage2():
    x0, y0, x1, y1 = 50, 112, 394, 54
    line = lambda x: y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    solid = lambda x: line(x) - 2.2 * math.sin((x - x0) / 34.0)
    half = lambda x: 3 + 8 * (x - x0) / (x1 - x0)
    xs = [x0 + i * (x1 - x0) / 56 for i in range(57)]
    up = [(x, solid(x) - half(x)) for x in xs]
    lo = [(x, solid(x) + half(x)) for x in reversed(xs)]
    band = 'M' + ' L'.join(f'{n(x)} {n(y)}' for x, y in up + lo[1:]) + ' Z'
    curve = 'M' + ' L'.join(f'{n(x)} {n(solid(x))}' for x in xs)
    pts = [(96, 104), (150, 94), (204, 84), (258, 75)]
    o = []
    o.append('<defs><marker id="p12-a2" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0 1L7 4L0 7Z" fill="#0f766e"/></marker></defs>')
    o.append('<rect x="6" y="6" width="408" height="142" rx="8" fill="#F4FBF9"/>')
    o.append('<path d="' + band + '" fill="#0f766e" fill-opacity=".16"/>')
    o.append('<path d="M50 112 L394 54" stroke="#0f766e" stroke-width="1.8" stroke-dasharray="7 5" fill="none"/>')
    o.append('<path d="' + curve + '" fill="none" stroke="#0f766e" stroke-width="2.6" stroke-linejoin="round"/>')
    o.append('<line x1="44" y1="120" x2="402" y2="120" stroke="#9db3b8" stroke-width="1.4" marker-end="url(#p12-a2)"/>')
    o.append('<line x1="44" y1="120" x2="44" y2="24" stroke="#9db3b8" stroke-width="1.4" marker-end="url(#p12-a2)"/>')
    o.append('<line x1="310" y1="24" x2="310" y2="120" stroke="#b45309" stroke-width="1.4" stroke-dasharray="4 4"/>')
    o.append('<path d="M112 44 L150 81" stroke="#64748b" stroke-width=".8" fill="none"/>')
    bars = ''.join(f'<line x1="{x}" y1="{y - 4.5}" x2="{x}" y2="{y + 4.5}"/>' for x, y in pts)
    o.append(f'<g stroke="#0f766e" stroke-width="1.6">{bars}</g>')
    o.append('<g fill="#0f766e">' + ''.join(f'<circle cx="{x}" cy="{y}" r="4"/>' for x, y in pts) + '</g>')
    o.append('<text x="36" y="33" font-size="10.5" font-weight="700" fill="#475569" text-anchor="end">ΔG‡</text>')
    o.append('<text x="402" y="139" font-size="11" font-weight="700" fill="#475569" text-anchor="end">特征空间 (F1–F4)</text>')
    o.append('<text x="58" y="36" font-size="12" font-weight="800" fill="#0f766e">基线 + 残差 δ(F1–F4)</text>')
    o.append('<text x="394" y="100" font-size="12" font-weight="800" fill="#0f766e" text-anchor="end">QM 物理基线</text>')
    o.append('<text x="215" y="113" font-size="11" font-weight="700" fill="#334155" text-anchor="middle">已知域</text>')
    o.append('<text x="320" y="34" font-size="12" font-weight="800" fill="#b45309">外推预警 σ↑</text>')
    return o


# ---------------------------------------------------------------- Stage 3: 正则化柱状图 + 有界门控
def stage3():
    o = []
    o.append('<defs><marker id="p12-a3" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0 1L7 4L0 7Z" fill="#b45309"/></marker></defs>')
    o.append('<line x1="44" y1="114" x2="214" y2="114" stroke="#9db3b8" stroke-width="1.4"/>')
    o.append('<line x1="44" y1="114" x2="44" y2="28" stroke="#9db3b8" stroke-width="1.4"/>')
    o.append('<text x="37" y="36" font-size="11" font-weight="700" fill="#475569" text-anchor="end">|w|</text>')
    o.append('<g fill="#cbd5e1"><rect x="146" y="107" width="10" height="7" rx="2"/><rect x="162" y="108" width="10" height="6" rx="2"/><rect x="175" y="112.5" width="12" height="1.5"/></g>')
    o.append('<rect x="64" y="64" width="16" height="50" rx="2" fill="#b45309"/>')
    o.append('<rect x="112" y="68" width="16" height="46" rx="2" fill="#b45309"/>')
    o.append('<text x="72" y="53" font-size="11" font-weight="800" fill="#b45309" text-anchor="middle">稳定性</text>')
    o.append('<text x="120" y="57" font-size="11" font-weight="800" fill="#b45309" text-anchor="middle">后处理</text>')
    o.append('<text x="181" y="96" font-size="11" font-weight="700" fill="#64748b" text-anchor="middle">冗余→0</text>')
    o.append('<path d="M214 77 H224" fill="none" stroke="#b45309" stroke-width="2" marker-end="url(#p12-a3)"/>')
    o.append('<text x="256" y="24" font-size="10.5" font-weight="800" fill="#b45309" text-anchor="middle">有界门控</text>')
    o.append('<rect x="223" y="32" width="66" height="90" rx="8" fill="#fff" stroke="#b45309" stroke-width="1.6"/>')
    o.append('<line x1="241.5" y1="40" x2="241.5" y2="113" stroke="#9db3b8" stroke-width="1.2"/>')
    o.append('<line x1="241.5" y1="113" x2="285" y2="113" stroke="#9db3b8" stroke-width="1.2"/>')
    o.append('<text x="236.5" y="47.5" font-size="9" font-weight="800" fill="#b45309" text-anchor="end">1</text>')
    o.append('<text x="236.5" y="115.5" font-size="9" font-weight="800" fill="#b45309" text-anchor="end">0</text>')
    o.append('<path d="M243.5 111 C 255.5 111, 259.5 50, 283.5 48" fill="none" stroke="#b45309" stroke-width="2.6" stroke-linecap="round"/>')
    o.append('<text x="256" y="138" font-size="10.5" font-weight="800" fill="#b45309" text-anchor="middle">η<tspan dy="3" font-size="7.5">3</tspan><tspan dy="-3"> ∈ (0,1)</tspan></text>')
    return o


SVG = {1: (stage1(), '0 0 304 157'), 2: (stage2(), '0 0 420 154'), 3: (stage3(), '0 0 304 157')}

with open(HTML, encoding='utf-8', newline='') as fh:
    lines = fh.read().split('\r\n')


def L(k):
    return lines[k - 1]


def expect(k, frag):
    assert frag in L(k), (k, L(k)[:90])


def sub1(k, old, new):
    expect(k, old)
    lines[k - 1] = L(k).replace(old, new)


# ---------- CSS ----------
expect(587, '.p12-why {flex:none;font-size:19px;color:#334155;line-height:1.45;margin-top:6px}')
expect(588, '.p12-why b {color:var(--ink);font-weight:750}')
expect(596, '.p12-lock-hd span {margin-left:auto;font-size:18px;color:var(--sub);font-weight:650}')
lines[586] = '.p12-why {flex:none;font-size:18px;color:#334155;line-height:1.3;margin-top:8px;white-space:nowrap}'
lines[587] = '.p12-why b {color:var(--deep);font-weight:800}'
lines[595:596] = ['.p12-lock-hd .p12-eq {margin-left:auto;flex:none;font-size:21px;font-weight:800;color:var(--teal-ink);background:#eaf6f3;border:1px solid #bfe2db;border-radius:9px;padding:5px 14px;white-space:nowrap}',
                  '.p12-eq i {font-style:italic;font-family:"Cambria Math",Cambria,Georgia,serif}']

# ---------- locate slide ----------
h = next(i for i, l in enumerate(lines) if '<section class="slide" id="p12"' in l)
end = next(i for i in range(h, h + 130) if lines[i].startswith('</section>'))
figs = [i for i in range(h, end) if '<div class="p12-fig"><svg viewBox=' in lines[i]]
assert len(figs) == 3, figs
for st, i in reversed(list(enumerate(figs, 1))):
    close = next(j for j in range(i, end) if lines[j].endswith('</svg></div>'))
    assert close - i < 30, (i, close)
    body, vb = SVG[st]
    lines[i:close + 1] = ['          <div class="p12-fig"><svg viewBox="' + vb + '" preserveAspectRatio="xMidYMid meet" fill="none" aria-hidden="true">'] + body + ['</svg></div>']
# re-locate after the SVG replacement (line counts changed)
h = next(i for i, l in enumerate(lines) if '<section class="slide" id="p12"' in l)
end = next(i for i in range(h, h + 130) if lines[i].startswith('</section>'))
card = lambda cls: next(i for i in range(h, end) if f'<div class="p12-sc {cls}">' in lines[i])


def edit_in(a, b, old, new):
    hits = [i for i in range(a, b) if old in lines[i]]
    assert len(hits) == 1, (old, hits)
    lines[hits[0]] = lines[hits[0]].replace(old, new)


WHY = {
    's1': '吸收离散条件非线性 · 有界门控防越界外推',
    's2': '仅拟合 QM 基线残差 · 原生输出外推不确定度 σ',
    's3': '主动压缩冗余自由度 · 防止拟合分离实验噪声',
}
starts = [card(c) for c in ('s1', 's2', 's3')] + [end]
for idx, cls in enumerate(('s1', 's2', 's3')):
    a, b = starts[idx], starts[idx + 1]
    i = next(i for i in range(a, b) if '<div class="p12-why"><b>为什么选它</b>：' in lines[i])
    lines[i] = f'          <div class="p12-why"><b>选型逻辑：</b>{WHY[cls]}</div>'
edit_in(starts[1], starts[2], '<h3>竞争成环<small>物理主力层</small></h3>', '<h3>竞争成环</h3>')
edit_in(starts[1], starts[2], '<span class="why-tag">全页焦点</span>', '<span class="why-tag">强物理先验</span>')
edit_in(starts[2], starts[3], '<span class="why-tag">噪声稀疏</span>', '<span class="why-tag">强噪声稀疏</span>')
edit_in(h, end, '<span>三条阶梯色条与上方三段严格对齐</span>',
        '<span class="p12-eq">总产率耦合：Y = <i>η</i><sub>1</sub> · <i>η</i><sub>2</sub> · <i>η</i><sub>3</sub></span>')

bak = os.path.join(T, 'index2.before_p12.html')
if not os.path.exists(bak):
    shutil.copy2(HTML, bak)
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write('\r\n'.join(lines))
txt = '\r\n'.join(lines)
print('ok | lines', len(lines), '| 为什么选它:', txt.count('为什么选它'), '| 选型逻辑:', txt.count('选型逻辑：'), '| 全页焦点:', txt.count('全页焦点'),
      '| 物理主力层:', txt.count('物理主力层'), '| 严格对齐:', txt.count('严格对齐'), '| 反应坐标 on p12 fig:', '反应坐标' in '\r\n'.join(lines[h:end]))
