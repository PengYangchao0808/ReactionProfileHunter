"""P11 重构补丁（记录用，不可重复执行）：2026-12-13 已对 P7 改后的 index2.html 应用一次。

把 P11（RPH-F 四维物理特征）去重瘦身：删卡片二级标题与理论来源行，中心区改为 2×2 关键词格，
来源压成单行，底部通栏改为模块接口链路图，页脚并入 PCCP 2020。
脚本按应用前的行内容断言旧结构，在新版文件上会直接断言失败；要再改 P11 请直接编辑 index2.html。
"""
"""One-shot patch (2026-12-13): rebuild P11 (RPH-F 四维物理特征) in index2.html.

删除卡片二级标题与重复的理论来源行；中心区改为 2×2 关键词格；底部通栏改为单行链路图；
页脚并入 PCCP 2020。按应用前的行内容断言，不可重复执行。
"""
import os, shutil, sys

HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'
T = os.path.join(os.environ['TEMP'], 'p7_figs')

with open(HTML, encoding='utf-8', newline='') as fh:
    lines = fh.read().split('\r\n')

def L(n):  # 1-based line
    return lines[n - 1]

def expect(n, prefix):
    assert L(n).strip().startswith(prefix), (n, L(n)[:70])

# ---------- locate CSS block ----------
expect(610, '/* ---- P11 · RPH-F')
expect(642, '.p11-foot {font-size:15px !important')
assert 'p11' not in L(643), L(643)[:60]

css = """/* ---- P11 · RPH-F：四维物理特征 · 三段式对齐卡片（图示 / 2×2 关键词 / 计算来源） ---- */
.p11-h1 {font-size:50px}
.p11-sub {margin:10px 0 0;font-size:24px;color:#4B5563;line-height:1.34;font-weight:500}
.p11 {flex:1;min-height:0;display:flex;flex-direction:column;gap:14px}
.p11-quads {flex:1;min-height:0;display:grid;grid-template-columns:repeat(4,1fr);gap:18px}
.p11-qcard {display:flex;flex-direction:column;min-height:0;background:#fff;border:1px solid var(--line);border-top:6px solid var(--c);border-radius:16px;padding:14px 18px 16px;overflow:hidden}
.p11-qcard.f1 {--c:#235984;--soft:#EDF3F9;--deep:#1b4569}
.p11-qcard.f2 {--c:#3b5fa3;--soft:#EDF1F9;--deep:#2c4a85}
.p11-qcard.f3 {--c:#0d8278;--soft:#E6F5F2;--deep:#095d56}
.p11-qcard.f4 {--c:#b45309;--soft:#FBF1E4;--deep:#8a3f08}
.p11-qhead {flex:none;display:flex;align-items:center;gap:10px;margin-bottom:10px}
.p11-qhead .fc {flex:none;font:750 19px/1 Arial,sans-serif;padding:6px 12px;border-radius:9px;background:var(--c);color:#fff;letter-spacing:.05em}
.p11-qhead h3 {font-size:27px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p11-qfig {flex:1 1 55%;min-height:0;display:grid;align-items:stretch;gap:8px}
.p11-qcard.f1 .p11-qfig,.p11-qcard.f4 .p11-qfig,.p11-qcard.f3 .p11-qfig {grid-template-columns:1fr}
.p11-qcard.f2 .p11-qfig {grid-template-columns:1.05fr .95fr}
.p11-qfig .cell {min-width:0;min-height:0;display:flex;align-items:center;justify-content:center}
.p11-qfig .lit {background:#FBFDFD;border:1px solid #e3ecee;border-radius:10px;padding:6px;overflow:hidden}
.p11-qfig img {display:block;width:100%;height:100%;object-fit:contain;min-height:0}
.p11-qfig svg {display:block;width:100%;height:100%;min-height:0}

/* 中心区：2×2 核心关键词格 */
.p11-kw {flex:none;display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px}
.p11-kw span {display:flex;align-items:center;justify-content:center;min-width:0;height:46px;padding:0 6px;background:var(--soft);border-radius:8px;font-size:21px;font-weight:700;line-height:1;color:var(--deep);white-space:nowrap;overflow:hidden}

/* 底部：单行计算来源 */
.p11-src {flex:none;display:flex;align-items:center;gap:8px;min-width:0;background:#fff;border:1px solid var(--line);border-left:4px solid var(--c);border-radius:10px;padding:10px 16px;margin-top:10px;white-space:nowrap;overflow:hidden}
.p11-src .sl {flex:none;font-size:18px;font-weight:800;color:var(--deep)}
.p11-src .sc {min-width:0;font-size:19px;font-weight:750;color:#1F2937;line-height:1.28}

/* 底部通栏：模块接口单行链路图 */
.p11-flow {display:flex;align-items:center;gap:12px;min-width:0;white-space:nowrap}
.p11-flow b {font-weight:800;color:#1F2937}
.p11-flow i {font-style:normal;font-weight:800;color:var(--teal-ink)}
#p11 .take.take-badge {font-size:25px;color:#1F2937}
#p11 .take.take-badge .take-tag {font-size:21px}
#p11 .page-footer {padding-right:92px}
.p11-foot {font-size:15px !important;line-height:1.3;white-space:nowrap;overflow:hidden}""".split('\n')

# ---------- locate HTML ----------
h = [i for i, l in enumerate(lines) if '<section class="slide" id="p11"' in l][0]  # 0-based index of <section>
assert h == 2856, h  # 0-based index of line 2857
hdr, take, foot = h + 1, None, None
for k in range(h, h + 110):
    if '<p class="p11-sub">' in lines[k]: hdr = k
    if 'class="take take-badge"' in lines[k]: take = k
    if 'class="p11-foot"' in lines[k]: foot = k
    if lines[k].startswith('</section>'): end = k; break
assert hdr == h + 1, hdr
assert lines[take - 1].strip() == '</div>' and lines[take + 1].strip() == '</div></div>', (lines[take - 1][:40], lines[take + 1][:40])
assert foot == take + 2 and lines[foot + 1].strip().startswith('<div class="notes">'), (foot, take, lines[foot + 1][:40])

def block(k):
    """k = 0-based index of the '.p11-qpts' line; returns the replacement for the 5-line qpts+src block."""
    assert 'class="p11-qpts"' in lines[k] and 'class="p11-src"' in lines[k + 1] and lines[k + 4].strip() == '</div>', (k, lines[k][:50])
    assert lines[k - 1].strip().endswith('</div>') and 'p11-qfig' in lines[k - 2], (k, lines[k - 1][:50])
    return lines[k - 1]

cards = [i for i in range(h, end) if 'class="p11-qpts"' in lines[i]]
assert len(cards) == 4, cards

body = [
    ('F1', ['FMO 能隙', '局部电荷', '位点键级', '局部极化'], 'RPH-C · L2 单点波函数分析'),
    ('F2', ['构象权重', '空间接近', '系综平均', 'TS 预组织'], 'RPH-C · L4 构象系综统计'),
    ('F3', ['活化能垒', '自由能变', '畸变作用', '成键异步'], 'RPH-C · L3/L2 验真 TS 与单点'),
    ('F4', ['平行能垒差', '通道排序', '区域选择', '立体偏好'], 'RPH-P 竞争网络 + RPH-C 多路径'),
]
new_blocks = []
ind = '        '
for _, kws, src in body:
    new_blocks.append([
        ind + '<div class="p11-kw">' + ''.join(f'<span>{k}</span>' for k in kws) + '</div>',
        ind + f'<div class="p11-src"><span class="sl">来源：</span><span class="sc">{src}</span></div>',
    ])

new_hdr = '  <header class="page-head"><div class="eyeline">模块 04　RPH-F（物理特征提炼）</div><h1 class="p11-h1">面向基元步骤的四维物理特征引擎</h1><p class="p11-sub">直接从上游量化资产与竞争网络提取四维可解释特征，零黑箱拟合。</p></header>'
new_take = '    <div class="take take-badge"><span class="take-tag">模块接口</span><div class="take-txt"><div class="p11-flow"><b>上游 RPH-P / RPH-C 资产</b><i>→</i><em class="hl-good">F1–F4 四维物理特征矩阵</em><i>→</i><b>下游 RPH-M 产率与选择性建模</b></div></div></div>'
old_foot = lines[foot]
needle = 'F2 原图 <i>J. Phys. Chem. Lett.</i> 2024 · F3'
assert old_foot.count(needle) == 1, old_foot[:80]
new_foot = old_foot.replace(needle, 'F2 原图 <i>J. Phys. Chem. Lett.</i> 2024；系综方法 <i>PCCP</i> 2020 · F3')

# ---------- assemble (edit from the bottom up so indices stay valid) ----------
lines[foot] = new_foot
lines[take] = new_take
for n, k in reversed(list(enumerate(cards))):
    lines[k:k + 5] = new_blocks[n]
lines[hdr] = new_hdr
lines[609:642] = css

bak = os.path.join(T, 'index2.before_p11.html')
if not os.path.exists(bak):
    shutil.copy2(HTML, bak)
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write('\r\n'.join(lines))
txt = '\r\n'.join(lines)
print('ok | lines', len(lines), '| p11-qpts left:', txt.count('p11-qpts'), '| p11-kw:', txt.count('class="p11-kw"'), '| p11-src:', txt.count('class="p11-src"'), '| PCCP in footer:', '系综方法 <i>PCCP</i> 2020' in txt)
