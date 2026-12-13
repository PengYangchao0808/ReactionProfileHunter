"""P13 重构补丁（记录用，不可重复执行）：2026-12-13 已对 index2.html 应用一次。

补齐顶部四卡等宽与正向箭头、卡片 04 改扁平矢量图标、悬浮绿虚线改为带起止锚点的闭环回流带，
右下“复杂中环稀缺性”面板改为左三级递减漏斗 + 右 ChemDraw 占位框（#phorbol-chemdraw-slot），
进度条移至两面板之下、新增紫色“攻坚靶点”条并与左侧“规模潜力”条齐平。
"""
"""One-shot patch (2026-12-13): rebuild parts of P13 (全局脉络与下一阶段计划) in index2.html.

1) 顶部四卡之间保留正向箭头；卡片 04 的小分子图换成扁平矢量图标。
2) 悬浮绿虚线换成带起止锚点的「闭环回流带」（04 底部 → 左行 → 上指 01 / 下指研究基础面板）。
3) 右下「复杂中环稀缺性」面板改为 左 42% 三级递减漏斗 + 右 58% ChemDraw 插图占位框（#phorbol-chemdraw-slot）。
4) 「当前 / 下一阶段」进度条移到两个面板之下、核心结论之上；新增紫色「攻坚靶点」条并与左侧「规模潜力」条对齐。
按应用前的行内容断言，不可重复执行。
"""
import os, shutil

HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'
T = os.path.join(os.environ['TEMP'], 'p7_figs')

with open(HTML, encoding='utf-8', newline='') as fh:
    lines = fh.read().split('\r\n')


def idx(frag, start=0, end=None):
    hits = [i for i in range(start, end if end is not None else len(lines)) if frag in lines[i]]
    assert len(hits) == 1, (frag[:60], hits)
    return hits[0]


def line_is(i, prefix):
    assert lines[i].strip().startswith(prefix), (i + 1, lines[i][:80])


# ===================================================================== CSS
c_stage = idx('.p13-stage {flex:0 0 292px;display:grid;')
assert c_stage < 1115
lines[c_stage] = lines[c_stage].replace('flex:0 0 292px', 'flex:none').replace('gap:0', 'column-gap:34px')
c_ml = idx('.p13-sc + .p13-sc {margin-left:34px}')
del lines[c_ml]
c_fig = idx('.p13-fig {flex:none;height:108px;')
lines[c_fig] = lines[c_fig].replace('height:108px', 'height:122px')
c_sc = idx('.p13-sc {position:relative;display:flex;flex-direction:column;')
assert 'overflow:hidden' in lines[c_sc]
lines[c_sc] = lines[c_sc].replace(';overflow:hidden', '')
c_row = idx('.p13-fig.row {gap:6px}')
line_is(c_row + 1, '.p13-fig.row>svg')
line_is(c_row + 2, '.p13-fig .ar')
del lines[c_row:c_row + 3]                       # only used by the removed RDKit row figure

c_loop = idx('.p13-loop {position:absolute;left:60px;right:60px;bottom:-17px;height:18px}')
line_is(c_loop + 1, '.p13-loop svg')
line_is(c_loop + 2, '.p13-loop span')
lines[c_loop:c_loop + 3] = """/* 闭环回流带：从卡片 04 底部居中引出，向左行进；左端上指卡片 01、下分支指向「研究基础」面板顶部。
   卡片中心 = (100% - 3×34px 间隙) / 8，与 .p13-stage 的四列网格严格对应。 */
.p13-loop {flex:none;position:relative;height:68px;margin:-12px 0}
.p13-loop i {position:absolute;display:block}
.p13-loop i.ln {left:calc((100% - 102px)/8);right:calc((100% - 102px)/8);top:34.75px;height:0;border-top:2.5px solid var(--teal-ink)}
.p13-loop i.st {right:calc((100% - 102px)/8 - 1.25px);top:0;width:2.5px;height:36px;background:var(--teal-ink)}
.p13-loop i.dot {right:calc((100% - 102px)/8 - 5px);top:31px;width:10px;height:10px;border-radius:50%;background:var(--teal-ink)}
.p13-loop i.up {left:calc((100% - 102px)/8 - 1.25px);top:9px;width:2.5px;height:27px;background:var(--teal-ink)}
.p13-loop i.uphd {left:calc((100% - 102px)/8 - 6px);top:0;width:0;height:0;border-left:6px solid transparent;border-right:6px solid transparent;border-bottom:11px solid var(--teal-ink)}
.p13-loop i.dn {left:calc((100% - 102px)/8 - 1.25px);top:36px;width:2.5px;height:23px;background:var(--teal-ink)}
.p13-loop i.dnhd {left:calc((100% - 102px)/8 - 6px);top:59px;width:0;height:0;border-left:6px solid transparent;border-right:6px solid transparent;border-top:9px solid var(--teal-ink)}
.p13-loop i.dir {top:31.25px;width:0;height:0;border-top:5px solid transparent;border-bottom:5px solid transparent;border-right:9px solid var(--teal-ink)}
.p13-loop i.dir.d1 {left:27%}
.p13-loop i.dir.d2 {left:73%}
.p13-loop .lab {position:absolute;left:calc((100% - 102px)/8 + 14px);font-size:12.5px;font-weight:700;color:var(--teal-ink);white-space:nowrap;line-height:1.2}
.p13-loop .lab.up {top:7px}
.p13-loop .lab.dn {top:44px}
.p13-loop .cap {position:absolute;left:50%;top:36px;transform:translate(-50%,-50%);background:#e4f4f1;border:1px solid #bfe2db;border-radius:999px;padding:5px 18px;font-size:14.5px;font-weight:750;color:var(--teal-ink);white-space:nowrap;line-height:1.25}""".split('\n')

c_prog = idx('.p13-prog {flex:none;display:flex;')
assert 'margin-top:10px' in lines[c_prog]
lines[c_prog] = lines[c_prog].replace('margin-top:10px', 'margin-top:0')

c_low = idx('.p13-low {flex:1;min-height:0;display:grid;grid-template-columns:1fr 1.08fr;gap:16px}')
line_is(c_low + 1, '.p13-panel {display:flex;flex-direction:column;')
lines[c_low:c_low + 2] = [lines[c_low], lines[c_low + 1], """/* 两个面板共享行轨道：标题 / 主体 / 总结条 / 脚注逐行对齐（总结条底部严格齐平）。不支持 subgrid 的浏览器回退为普通弹性列。 */
@supports (grid-template-rows:subgrid){
.p13-low {grid-template-rows:auto minmax(0,1fr) auto auto;row-gap:6px}
.p13-panel {display:grid;grid-template-rows:subgrid;grid-row:1/-1}
}
.p13-fnd {display:flex;flex-direction:column;min-height:0}"""]

c_pyr = idx('.p13-pyr {flex:1;min-height:0;display:grid;grid-template-columns:1.05fr 1fr;gap:8px;overflow:hidden}')
c_ring = idx('.p13-lv .ring {display:flex;align-items:center;justify-content:center}')
assert c_ring - c_pyr == 11, (c_pyr, c_ring)
lines[c_pyr:c_ring + 1] = """/* 右下面板主体：左 42%（递减箭头 + 三级漏斗）+ 紫色短箭头 + 右 58%（ChemDraw 插图占位框），同一网格保证箭头与第 ③ 层同行 */
.p13-pyr {flex:1;min-height:0;display:grid;grid-template-columns:58px minmax(0,1fr) 1.59fr;column-gap:8px;min-width:0}
.p13-decay {display:flex;flex-direction:column;align-items:center;gap:5px;padding:2px 0 0;min-height:0}
.p13-decay .ax {flex:1;min-height:16px;width:3px;border-radius:2px;background:linear-gradient(#0f766e,#6d28d9)}
.p13-decay .tri {width:0;height:0;border-left:6px solid transparent;border-right:6px solid transparent;border-top:9px solid #6d28d9}
.p13-decay span {font-size:12px;font-weight:700;color:var(--mute);white-space:nowrap;line-height:1.2}
.p13-tiers {position:relative;min-width:0;min-height:0;display:grid;grid-template-rows:repeat(3,minmax(0,1fr));row-gap:8px}
.p13-ftier {justify-self:center;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;min-height:0;clip-path:polygon(0 0,100% 0,90% 100%,10% 100%);font-size:16px;font-weight:800;line-height:1.15;white-space:nowrap;text-align:center}
.p13-ftier small {font-size:12px;font-weight:650;line-height:1.15}
.p13-ftier.t1 {width:100%;background:#dff1ec;color:#075c54}
.p13-ftier.t2 {width:84%;background:#e3ecf6;color:#1d4ed8}
.p13-ftier.t3 {width:68%;background:#6d28d9;color:#fff}
.p13-ftier.t3 small {color:#ede9fe}
.p13-tier-arrow {position:absolute;right:-8px;width:calc(16% + 8px);top:calc(83.333% + 2.667px);height:0;border-top:2.5px solid #6d28d9}
.p13-tier-arrow::after {content:"";position:absolute;right:-1px;top:-5px;border-left:9px solid #6d28d9;border-top:5px solid transparent;border-bottom:5px solid transparent}
.p13-slot {display:flex;flex-direction:column;min-height:0;min-width:0;border:1.5px dashed #A78BFA;border-radius:10px;background:#faf8fd;padding:8px 12px 10px}
.p13-slot-t {flex:none;text-align:center;font-size:14.5px;font-weight:800;color:#6d28d9;line-height:1.25;white-space:nowrap}
.p13-slot-body {flex:1;min-height:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;text-align:center;background:#fff;border:1px dashed #d9cef2;border-radius:8px;margin-top:8px;padding:10px}
.p13-slot-body b {font-size:16px;font-weight:750;color:#9ca3af;letter-spacing:.02em;line-height:1.25}
.p13-slot-body span {font-size:12px;color:#a8aeb6;line-height:1.35}
.p13-tgt {flex:none;margin-top:8px;display:flex;align-items:center;gap:10px;font-size:14px;color:var(--ink);background:#f6f2fc;border:1px dashed #A78BFA;border-radius:8px;padding:6px 12px;line-height:1.3}
.p13-tgt b {font-size:20px;color:#6d28d9;white-space:nowrap}
.p13-tgt span {color:var(--sub)}""".split('\n')

# ===================================================================== HTML
s = idx('<section class="slide" id="p13"')
e = next(i for i in range(s, s + 2000) if lines[i].startswith('</section>'))

# --- card 04 figure: RDKit molecule row -> flat vector icon
f4 = idx('<div class="p13-fig row"><svg', s, e)
f4c = next(i for i in range(f4, f4 + 800) if lines[i].endswith('</svg></div>'))
assert 'class="p13-desc"' in lines[f4c + 1]
FIG4 = '''        <div class="p13-fig"><svg viewBox="0 0 150 100" fill="none" aria-hidden="true"><rect width="150" height="100" fill="#fbfdfd"/>
<g stroke="#b45309" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M30 44 L42 37 L54 44 L54 58 L42 65 L30 58 Z"/><path d="M42 37 L42 26"/><path d="M54 58 L64 64"/><path d="M30 44 L20 38"/></g>
<g fill="#b45309"><circle cx="42" cy="24" r="2.4"/><circle cx="65.5" cy="65" r="2.4"/><circle cx="18.5" cy="37" r="2.4"/></g>
<path d="M103.6 56 L126.4 56 L130 66 Q132 72 126 72 L104 72 Q98 72 100 66 Z" fill="#fdf1de"/>
<path d="M107 22 H123 M110 22 V38 L100 66 Q98 72 104 72 L126 72 Q132 72 130 66 L120 38 V22" stroke="#b45309" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="129" cy="29" r="9" fill="#0f766e"/><path d="M124.5 29 L128 32.5 L134 25.5" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M76 47 H93" stroke="#0f766e" stroke-width="2.2" stroke-linecap="round"/><path d="M91 42.5 L97 47 L91 51.5 Z" fill="#0f766e"/>
<text x="75" y="91" font-size="9.5" fill="#54707a" text-anchor="middle">候选分子 → 湿实验验证（预测—实验对照）</text></svg></div>'''
lines[f4:f4c + 1] = FIG4.split('\n')

# --- loop band
s = idx('<section class="slide" id="p13"')
e = next(i for i in range(s, s + 1500) if lines[i].startswith('</section>'))
lo = idx('<div class="p13-loop"><svg viewBox="0 0 1600 18"', s, e)
assert '实验数据回流 → 规律修正与模型迭代' in lines[lo + 2] and lines[lo + 2].endswith('</span></div>')
LOOP = '''      <div class="p13-loop" aria-label="闭环回流：从 04 实验验证回到 01 规律阐释，并沉淀至研究基础反应库"><i class="ln"></i><i class="st"></i><i class="dot"></i><i class="up"></i><i class="uphd"></i><i class="dn"></i><i class="dnhd"></i><i class="dir d1"></i><i class="dir d2"></i><span class="lab up">回到 01 · 规律与模型</span><span class="lab dn">沉淀至研究基础 · 反应库</span><span class="cap">⟲ 闭环迭代：湿实验实测产率 / dr / 失败例　──▶　反哺 [3+2] 反应库 &amp; 校准 RPH-M 残差</span></div>'''
assert lines[lo + 3].strip() == '</div>', lines[lo + 3]
lines[lo:lo + 4] = ['    </div>', '    ' + LOOP.strip()]

# --- progress strip: move below the two panels (directly above 核心结论)
prog = idx('<div class="p13-prog">', s, e)
prog_line = lines.pop(prog)
core = idx('<div class="p13-core">', s, e)
lines.insert(core, prog_line)

# --- left panel: wrap funnel + stack + legend so the panel has exactly four grid rows
fu = idx('<div class="p13-funnel">', s, e)
lg = idx('<div class="p13-legend">', s, e)
src = idx('<div class="p13-src">', s, e)
assert fu < lg < src and 'p13-est' in lines[src - 1]
lines[fu:lg + 1] = ['        <div class="p13-fnd">'] + lines[fu:lg + 1] + ['        </div>']

# --- right panel body + note
pyr = idx('<div class="p13-pyr">', s, e)
note = idx('<div class="p13-note">', s, e)
assert lines[note - 1].strip() == '</div>' and '<div class="p13-pyr-l"><svg' in lines[pyr + 1]
RIGHT = '''        <div class="p13-pyr">
          <div class="p13-decay"><i class="ax"></i><i class="tri"></i><span>文献递减</span></div>
          <div class="p13-tiers">
            <div class="p13-ftier t1">① 分子间常规 [3+2]<small>文献丰富</small></div>
            <div class="p13-ftier t2">② 分子内 5–6 元并环<small>研究较多</small></div>
            <div class="p13-ftier t3">③ 7–11 元复杂中环<small>极度稀缺</small></div>
            <i class="p13-tier-arrow" aria-hidden="true"></i>
          </div>
          <div class="p13-slot">
            <div class="p13-slot-t">代表性攻坚靶点 · Phorbol 5/7/6/3 关键环化</div>
            <div class="p13-slot-body" id="phorbol-chemdraw-slot"><b>[ ChemDraw 高清结构式插图区 ]</b><span>建议替换：底物 → 分子内 [3+2] 环化 → Phorbol 5/7/6/3 骨架（透明 SVG / PNG）</span></div>
          </div>
        </div>
        <div class="p13-tgt"><b>攻坚靶点</b><span>Phorbol 5/7/6/3 关键环化：首批“预测 → 湿实验验证”的未知环化对象（尚未完成）</span></div>'''
lines[pyr:note] = RIGHT.split('\n')
note = idx('<div class="p13-note">', s, e)
old_tail = '右列结构为真实文献记录：① 验证例 C-苯基-N-甲基硝酮 + 乙烯；② real_nitrone_001（DOI 10.1039/b800840j）；④ Phorbol 5/7/6/3 骨架（Kawamura et al., Nature 2016）。</div>'
assert lines[note].count(old_tail) == 1, lines[note][-200:]
lines[note] = lines[note].replace(old_tail, '右框为 ChemDraw 插图预留位（尚未绘制）：拟表达底物 → 分子内 [3+2] 环化 → Phorbol 5/7/6/3 骨架；骨架参考 Kawamura et al., Nature 2016；验证例 real_nitrone_001（DOI 10.1039/b800840j）。</div>')

bak = os.path.join(T, 'index2.before_p13.html')
if not os.path.exists(bak):
    shutil.copy2(HTML, bak)
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write('\r\n'.join(lines))
txt = '\r\n'.join(lines)
print('ok | lines', len(lines), '| phorbol-chemdraw-slot:', txt.count('id="phorbol-chemdraw-slot"'), '| rdkit svgs left on p13:',
      txt[s:e].count("xmlns:rdkit='http://www.rdkit.org/xml'"), '| p13-tier:', txt.count('p13-tier-arrow'), '| p13-tgt:', txt.count('class="p13-tgt"'))
