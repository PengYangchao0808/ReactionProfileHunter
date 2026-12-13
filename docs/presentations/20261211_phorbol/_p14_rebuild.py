"""P14 重构补丁（记录用，不可重复执行）：2026-12-13 已对 index2.html 应用一次。

修正全部“鄄”→“郄”（含眉标、分工栏、讲者备注），重绘三张 SVG 示意图（零框字冲突），
精简三卡 bullet 为单行，下方改为与上方三卡边缘对齐的三列等宽卡片，瘦身绿色通栏与页脚。
"""
"""One-shot patch (2026-12-13): rebuild P14 (深化跨组协同) in index2.html.

1) 修正全部“鄄”→“郄”（含眉标、分工栏、讲者备注）。
2) 重绘三张 SVG 示意图（viewBox 340×210，所有框内文字留白充裕、零框字冲突）。
3) 精简三卡 bullet 为单行；下方协同区块改为与上方三卡左右边缘严格对齐的三列等宽卡片，
   删去“合作定位与成果探讨 / 专为导师讨论设计”；瘦身绿色通栏与页脚。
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


# ---- Tiny P13 polish: prevent orphan "PNG）" wrap in ChemDraw placeholder subtitle ----
p13_slot = idx('id="phorbol-chemdraw-slot"')
old_sub = '骨架（透明 SVG / PNG）</span>'
if old_sub in lines[p13_slot]:
    lines[p13_slot] = lines[p13_slot].replace(old_sub, '骨架<br>（透明 SVG / PNG）</span>')

# ---- P14 CSS ----
c_collab = idx('.p14-collab {flex:none;display:grid;grid-template-columns:126px repeat(3,1fr);')
c_last = idx('.p14-cl + .p14-cl {padding-left:18px;border-left:1.5px solid #e2eaee}')
assert c_last - c_collab == 6, (c_collab, c_last)
lines[c_collab:c_last + 1] = """.p14-collab {flex:none;display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.p14-cl {display:flex;flex-direction:column;gap:4px;min-width:0;background:#f8fafc;border:1px solid #dfe8ec;border-radius:14px;padding:13px 20px}
.p14-cl b {font-size:18px;font-weight:800;color:var(--teal-ink);white-space:nowrap;margin-bottom:2px}
.p14-cl span {font-size:16px;line-height:1.38;color:var(--sub);white-space:nowrap}""".split('\n')

c_pt = idx('.p14-pt {display:grid;grid-template-columns:9px 1fr;')
lines[c_pt] = lines[c_pt].replace('font-weight:650}', 'font-weight:650;white-space:nowrap}')

# ---- P14 HTML ----
s = idx('<section class="slide" id="p14"')
e = next(i for i in range(s, s + 200) if lines[i].startswith('</section>'))

# Keep the speaker notes, fixing the typo in them too
notes_i = idx('<div class="notes">', s, e)
notes_line = lines[notes_i].replace('鄄博宇', '郄博宇')
assert '鄄' not in notes_line

SVG1 = """          <div class="p14-fig"><svg viewBox="0 0 340 210" fill="none" aria-hidden="true">
  <!-- Left stack: generous box padding -->
  <rect x="14" y="22" width="154" height="36" rx="9" fill="#e8effc" stroke="#9fb9e0" stroke-width="1.5"/>
  <text x="91" y="44.5" font-size="11.5" fill="#1d4ed8" font-weight="750" text-anchor="middle">NVIDIA 流匹配基座</text>
  <rect x="14" y="70" width="154" height="36" rx="9" fill="#c7d8f6" stroke="#7ea1dd" stroke-width="1.5"/>
  <text x="91" y="92.5" font-size="11.5" fill="#1e3a8a" font-weight="750" text-anchor="middle">+ SO(3) 手性约束</text>
  <path d="M91 108 V134" stroke="#1d4ed8" stroke-width="2.4" stroke-linecap="round"/>
  <polygon points="91,142 84.5,131 97.5,131" fill="#1d4ed8"/>
  <rect x="14" y="144" width="154" height="36" rx="9" fill="#1d4ed8"/>
  <text x="91" y="166.5" font-size="12.5" fill="#ffffff" font-weight="750" text-anchor="middle">StereoFlow</text>
  <!-- Right comparison: compact 6-rings + vector X / check icons -->
  <g stroke="#1d3a46" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
    <path d="M206 48 L224 38 L242 48 L242 68 L224 78 L206 68 Z"/>
    <path d="M242 48 L254 41"/><path d="M224 78 L224 94" stroke-dasharray="3 3"/>
    <path d="M206 48 L194 41" stroke="#a54b36" stroke-width="2.6"/>
    <path d="M206 142 L224 132 L242 142 L242 162 L224 172 L206 162 Z"/>
    <path d="M242 142 L254 135"/><path d="M224 172 L224 188" stroke-dasharray="3 3"/>
    <path d="M206 142 L194 135" stroke="#07625b" stroke-width="2.6"/>
  </g>
  <line x1="186" y1="108" x2="326" y2="108" stroke="#dfe8ec" stroke-width="1.2" stroke-dasharray="4 4"/>
  <circle cx="292" cy="52" r="13" fill="#fae7df" stroke="#d99a86" stroke-width="1.5"/>
  <path d="M287 47 L297 57 M297 47 L287 57" stroke="#a54b36" stroke-width="2.2" stroke-linecap="round"/>
  <text x="292" y="83" font-size="11.5" fill="#a54b36" font-weight="700" text-anchor="middle">手性翻转</text>
  <circle cx="292" cy="146" r="13" fill="#dff2ec" stroke="#8ecabd" stroke-width="1.5"/>
  <path d="M286.5 146 L290.5 150 L298 141.5" stroke="#07625b" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
  <text x="292" y="177" font-size="11.5" fill="#07625b" font-weight="700" text-anchor="middle">零翻转保真</text>
</svg></div>"""

SVG2 = """          <div class="p14-fig"><svg viewBox="0 0 340 210" fill="none" aria-hidden="true">
  <defs>
    <marker id="p14-arr" markerWidth="9" markerHeight="9" refX="6.5" refY="4.5" orient="auto"><path d="M0 1L8 4.5L0 8Z" fill="#0f766e"/></marker>
    <marker id="p14-garr" markerWidth="7" markerHeight="7" refX="5" refY="3.5" orient="auto"><path d="M0 1L6 3.5L0 6Z" fill="#94a3b8"/></marker>
  </defs>
  <rect x="14" y="18" width="138" height="30" rx="8" fill="#e4f4f1" stroke="#9fd3c7" stroke-width="1.4"/>
  <text x="83" y="37" font-size="11" fill="#075c54" font-weight="750" text-anchor="middle">反应物 / 产物端点</text>
  <rect x="14" y="58" width="138" height="30" rx="8" fill="#eef6f5" stroke="#b9d9d2" stroke-width="1.4"/>
  <text x="83" y="77" font-size="11" fill="#095d56" font-weight="750" text-anchor="middle">低成本 xTB 特征</text>
  <!-- Clearer dashed wandering blind search (skipped) -->
  <path d="M22 166 C 40 146, 52 118, 72 126 C 92 134, 106 106, 128 112 C 144 116, 158 100, 174 102" fill="none" stroke="#94a3b8" stroke-width="2" stroke-dasharray="5 4" marker-end="url(#p14-garr)"/>
  <text x="82" y="189" font-size="11" fill="#64748b" font-weight="700" text-anchor="middle">盲搜轨迹（跳过）</text>
  <!-- PES profile -->
  <line x1="152" y1="170" x2="326" y2="170" stroke="#9db3b8" stroke-width="1.5"/>
  <path d="M158 160 C 186 160, 200 72, 226 72 C 252 72, 268 158, 322 162" stroke="#0f766e" stroke-width="3" fill="none"/>
  <circle cx="226" cy="72" r="13" fill="rgba(15,118,110,0.16)"/>
  <circle cx="226" cy="72" r="7" fill="#0f766e"/>
  <path d="M156 73 H207" fill="none" stroke="#0f766e" stroke-width="2.5" marker-end="url(#p14-arr)"/>
  <line x1="250" y1="50" x2="236" y2="62" stroke="#8ecabd" stroke-width="1.4"/>
  <rect x="238" y="20" width="88" height="28" rx="14" fill="#e4f4f1" stroke="#8ecabd" stroke-width="1.4"/>
  <text x="282" y="38.5" font-size="11.5" fill="#075c54" font-weight="800" text-anchor="middle">★ TS 初猜</text>
  <text x="239" y="189" font-size="11" fill="#4a6570" font-weight="700" text-anchor="middle">反应坐标</text>
</svg></div>"""

SVG3 = """          <div class="p14-fig"><svg viewBox="0 0 340 210" fill="none" aria-hidden="true">
  <defs>
    <marker id="p14-updn" markerWidth="7" markerHeight="7" refX="4.5" refY="3.5" orient="auto"><path d="M0.5 0.8L6.5 3.5L0.5 6.2Z" fill="#0f172a"/></marker>
  </defs>
  <!-- Top layer -->
  <rect x="36" y="12" width="268" height="32" rx="9" fill="#e9eef3" stroke="#b6c3cf" stroke-width="1.5"/>
  <text x="170" y="32.5" font-size="12" fill="#0f172a" font-weight="800" text-anchor="middle">AI 模型 / Agent 调用</text>
  <!-- Centered bidirectional connector with capsule badge -->
  <line x1="170" y1="54" x2="170" y2="48" stroke="#0f172a" stroke-width="2" marker-end="url(#p14-updn)"/>
  <line x1="170" y1="80" x2="170" y2="87" stroke="#0f172a" stroke-width="2" marker-end="url(#p14-updn)"/>
  <rect x="114" y="55" width="112" height="24" rx="12" fill="#f1f5f9" stroke="#64748b" stroke-width="1.3"/>
  <text x="170" y="71" font-size="11" fill="#334155" font-weight="750" text-anchor="middle">统一算子接口</text>
  <!-- Middle: 3 strictly equal-width operator blocks -->
  <rect x="16" y="92" width="96" height="36" rx="9" fill="#ffffff" stroke="#0f172a" stroke-width="1.8"/>
  <text x="64" y="114.5" font-size="12" fill="#0f172a" font-weight="800" text-anchor="middle">采样算子</text>
  <rect x="122" y="92" width="96" height="36" rx="9" fill="#ffffff" stroke="#0f172a" stroke-width="1.8"/>
  <text x="170" y="114.5" font-size="12" fill="#0f172a" font-weight="800" text-anchor="middle">TS 算子</text>
  <rect x="228" y="92" width="96" height="36" rx="9" fill="#ffffff" stroke="#0f172a" stroke-width="1.8"/>
  <text x="276" y="114.5" font-size="12" fill="#0f172a" font-weight="800" text-anchor="middle">IRC 验真</text>
  <!-- Lower centered bidirectional arrows -->
  <line x1="163" y1="133" x2="163" y2="156" stroke="#0f172a" stroke-width="2.2" marker-end="url(#p14-updn)"/>
  <line x1="177" y1="158" x2="177" y2="135" stroke="#0f172a" stroke-width="2.2" marker-end="url(#p14-updn)"/>
  <!-- Bottom solver layer -->
  <rect x="24" y="164" width="292" height="32" rx="9" fill="#f1f5f9" stroke="#cbd5e1" stroke-width="1.5"/>
  <text x="170" y="184.5" font-size="11.5" fill="#334155" font-weight="800" text-anchor="middle">xTB / ORCA / DFT 求解器（底层封装）</text>
</svg></div>"""

NEW_P14 = f"""<section class="slide" id="p14" data-title="深化跨组协同：共建三大底层 AI 引擎与算子化设施">
  <header class="page-head"><div class="eyeline">跨组合作 · AI4Science 底层引擎（联合 郄博宇课题组）</div><h1 class="p14-h1">深化跨组协同：共建三大底层 AI 引擎与算子化设施</h1></header>
  <div class="page-body">
    <div class="p14-stage">

      <div class="p14-tri">
        <div class="p14-card k1">
          <div class="p14-hd"><span class="num">01</span><h3>StereoFlow</h3><span class="pill">构象层 · 赋能 L4</span></div>
          <div class="p14-tag">改进英伟达模型，严守立体手性</div>
{SVG1}
          <div class="p14-pts">
            <div class="p14-pt"><i></i><span>面向复杂分子改进流匹配生成基座</span></div>
            <div class="p14-pt"><i></i><span>引入 SO(3) 约束，杜绝骨架手性翻转</span></div>
          </div>
          <div class="p14-feed"><span class="lb">反哺</span>独立 AI 方法论文 · 替代传统构象遍历 → RPH-C L4</div>
        </div>

        <div class="p14-card k2">
          <div class="p14-hd"><span class="num">02</span><h3>PES2TS</h3><span class="pill">过渡态层 · 赋能 L3</span></div>
          <div class="p14-tag">势能面驱动的过渡态精准预测</div>
{SVG2}
          <div class="p14-pts">
            <div class="p14-pt"><i></i><span>融合端点特征与低成本 xTB 势能面</span></div>
            <div class="p14-pt"><i></i><span>缩小鞍点搜索空间，加速 TS 收敛</span></div>
          </div>
          <div class="p14-feed"><span class="lb">反哺</span>独立计算化学算法 · 提升 TS 自动命中率 → RPH-C L3</div>
        </div>

        <div class="p14-card k3">
          <div class="p14-hd"><span class="num">03</span><h3>CCCP</h3><span class="pill">算子底座 · 赋能全链路</span></div>
          <div class="p14-tag">计算化学流程的标准化算子化</div>
{SVG3}
          <div class="p14-pts">
            <div class="p14-pt"><i></i><span>零散脚本抽象为原子化可复用算子</span></div>
            <div class="p14-pt"><i></i><span>统一 I/O 与验真门禁，支持规模调用</span></div>
          </div>
          <div class="p14-feed"><span class="lb">反哺</span>开源算子基础设施 · 支撑模型训练与闭环 → 全流程</div>
        </div>
      </div>

      <div class="p14-collab">
        <div class="p14-cl"><b>双方分工互补</b><span>我方：化学场景 · 物理数据 · 湿实验验真</span><span>郄老师组：生成模型架构 · 算法理论</span></div>
        <div class="p14-cl"><b>成果独立出口</b><span>StereoFlow / PES2TS 独立产出 AI4Science 论文</span><span>CCCP 沉淀为长期复用开源算子库</span></div>
        <div class="p14-cl"><b>主线无痛反哺</b><span>不占 [3+2] / Phorbol 研发进度</span><span>成熟后经 CCCP 接口热插拔接入 RPH-C</span></div>
      </div>

    </div>
    <div class="take take-badge"><span class="take-tag">协同价值</span><span class="take-txt">边界清晰、独立产出，通过<em class="hl-good tight-r">标准化算子</em>无缝反哺全合成主线。</span></div>
  </div>
  <footer class="page-footer"><div>PES2TS 与 StereoFlow（原 AvgFlow）均为 CCCP 子项目 · 架构与试点设计方案</div><b>14/15</b></footer>
{notes_line}
</section>"""

lines[s:e + 1] = NEW_P14.split('\n')

bak = os.path.join(T, 'index2.before_p14.html')
if not os.path.exists(bak):
    shutil.copy2(HTML, bak)
txt = '\r\n'.join(lines)
assert '鄄' not in txt, 'stray 鄄 still in deck!'
assert '专为导师讨论设计' not in txt
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write(txt)
print('ok | lines', len(lines), '| 鄄 left:', txt.count('鄄'), '| 郄 count:', txt.count('郄'))
