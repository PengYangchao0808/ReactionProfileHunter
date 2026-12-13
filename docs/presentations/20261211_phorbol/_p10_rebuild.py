"""P10 内容升级补丁（记录用，不可重复执行）：2026-12-13 已对 index2.html 应用一次。

保持原布局与配色，只替换科学内容：标题与署名、RPH V4 → RPH-C V5.1 双流程对照、
L4 构象 benchmark（历史 7.6× 压缩为一行，B/C 两组为主体）、L3 反向 SE-GSM 示意、
L2 多保真预算条、底部总结与页脚。所有数字按 RPH@5562e3c 文档与本地
40_data/v5_batch/_analysis 复核，出处与保留意见写在该页讲者备注里。
新增 CSS 全部为 .p10- 前缀或 #p10 作用域，追加在 P10 样式块末尾。
"""
"""One-shot patch (2026-12-13): content upgrade of P10 (RPH-C 分级量化计算引擎) in index2.html.

保持原布局、卡片尺寸与配色，只替换科学内容、benchmark 数据、内部示意图与贡献署名。
数据口径均按 RPH@5562e3c 文档与本地 40_data/v5_batch/_analysis 复核结果（见讲者备注）。
新增 CSS 规则全部以 .p10- 前缀或 #p10 作用域写在 P10 样式块末尾，不改任何既有规则。
按应用前的行内容断言，不可重复执行。
"""
import os

HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'

with open(HTML, encoding='utf-8', newline='') as fh:
    lines = fh.read().split('\r\n')


def idx(frag, start=0, end=None):
    hits = [i for i in range(start, end if end is not None else len(lines)) if frag in lines[i]]
    assert len(hits) == 1, (frag[:70], hits)
    return hits[0]


# ------------------------------------------------------------------ CSS (append-only, P10 scope)
c_last = idx('.p10-leg i.low {')
nxt = idx('.p10-leg i.low {') + 1
assert 'p10' not in lines[nxt][:20], lines[nxt][:80]
CSS = """/* P10 · 2026-12-13 内容升级（V5.1 benchmark @5562e3c）：以下规则只作用于 #p10，不改既有规则 */
#p10 .page-head {position:relative}
.p10-cred {position:absolute;right:0;top:0;font-size:16px;font-weight:650;color:var(--mute);white-space:nowrap;line-height:1.3}
#p10 .p10-fnode {padding-top:5px;padding-bottom:5px}
#p10 .p10-tsflex {grid-template-columns:minmax(0,42fr) minmax(0,58fr)}
#p10 .p10-tsfig {min-width:0}
#p10 .p10-cost b {font-size:36px}
#p10 .p10-cost span {font-size:14.5px;margin-top:1px}
.p10-prob {margin-top:8px;padding-top:7px;border-top:1.5px dashed #e6d6cf;text-align:center;font-size:16.5px;font-weight:700;color:#8c4a36;white-space:nowrap}
.p10-prob b {color:var(--clay);margin-right:8px}
.p10-lane.new .p10-cost {border-left-color:#cfe6e1}
.p10-lane.new .p10-cost b {color:var(--teal-ink)}
.p10-lane.new .p10-cost span {color:#3f7a70}
.p10-bench {width:100%;display:flex;flex-direction:column;gap:7px}
.p10-bhist {font-size:14.5px;line-height:1.3;color:var(--mute);white-space:nowrap;text-align:center}
.p10-bhist b {color:#4b5d66;font-weight:800}
.p10-bgroup {display:flex;flex-direction:column;gap:5px}
.p10-bghd {display:flex;align-items:center;gap:8px;font-size:16.5px;font-weight:800;color:var(--ink);line-height:1.2;white-space:nowrap}
.p10-bghd .tag {font:750 12.5px/1 Arial,sans-serif;color:#fff;background:#64748b;border-radius:5px;padding:3px 6px}
.p10-bghd i {margin-left:auto;font-style:normal;font-weight:800;color:var(--teal-ink);white-space:nowrap}
.p10-bench .p10-brow {grid-template-columns:138px 1fr 96px;gap:10px}
.p10-bench .p10-brow .nm {font-size:16px}
.p10-bench .p10-brow .bar {height:22px}
.p10-bench .p10-brow .val {font-size:19px}
.p10-bench .p10-brow .bar i.open {width:86%}
.p10-bench .p10-brow .bar i.tail {left:86%;width:14%;border:2px dashed #b04a2f;border-left:none;border-radius:0 7px 7px 0;background:repeating-linear-gradient(90deg,rgba(176,74,47,.25) 0 6px,transparent 6px 12px)}
.p10-bench .p10-brow .bar i.fast {min-width:6px}
.p10-bnote {font-size:14px;line-height:1.25;color:var(--mute);white-space:nowrap;padding-left:148px}
.p10-paradigm {display:flex;align-items:center;justify-content:center;gap:6px;font-size:14px;font-weight:700;color:var(--sub);white-space:nowrap}
.p10-paradigm s {-webkit-text-decoration-color:#c05a3c;text-decoration-color:#c05a3c;text-decoration-thickness:2px;color:#8c4a36}
.p10-paradigm span {background:#e7f5f1;border:1px solid #bfe0d8;border-radius:999px;padding:3px 8px;color:var(--teal-ink)}
.p10-paradigm i {font-style:normal;font-weight:800;color:var(--teal-ink)}
#p10 .p10-bigmul {margin-top:0}
#p10 .p10-bigmul b {font-size:58px;color:var(--teal-ink)}
#p10 .p10-bigmul span {font-size:18px}
.p10-ircnote {font-size:14.5px;font-weight:650;color:var(--mute);text-align:center;line-height:1.25;white-space:nowrap}
.p10-budget {flex:none;width:100%;display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.p10-budget .p10-bd {display:flex;align-items:baseline;justify-content:center;gap:7px;background:#f3f7f6;border:1px solid #dde8e6;border-radius:9px;padding:6px 8px;min-width:0}
.p10-budget .p10-bd b {font:750 24px/1 Arial,sans-serif;color:var(--teal-ink);white-space:nowrap}
.p10-budget .p10-bd span {font-size:14.5px;font-weight:700;color:var(--sub);white-space:nowrap}
.p10-budget-cap {flex:none;font-size:13.5px;color:var(--mute);text-align:center;line-height:1.2;white-space:nowrap;margin-top:3px}""".split('\n')
lines[nxt:nxt] = CSS
css_lo, css_hi = c_last + 1, c_last + 1 + len(CSS)          # 0-based insertion window [css_lo, css_hi)

# ------------------------------------------------------------------ HTML
s = idx('<section class="slide" id="p10"')
e = next(i for i in range(s, s + 200) if lines[i].startswith('</section>'))
img = next(l for l in lines[s:e] if '<figure class="p10-tsfig"><img' in l)
assert img.rstrip().endswith('</figure>')

L3_SVG = """              <div class="p10-saddle"><svg viewBox="0 0 300 256" fill="none" aria-hidden="true">
                <defs>
                  <marker id="p10-arr" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#0d9488"/></marker>
                  <marker id="p10-garr" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#2563eb"/></marker>
                </defs>
                <line x1="24" y1="14" x2="24" y2="214" stroke="#9db3b8" stroke-width="1.8"/>
                <line x1="24" y1="214" x2="292" y2="214" stroke="#9db3b8" stroke-width="1.8"/>
                <text x="14" y="24" font-size="12" fill="#54707a" font-weight="700" text-anchor="middle">E</text>
                <path d="M34 196 C 74 196, 96 64, 138 64 C 180 64, 202 178, 286 184" stroke="#0d9488" stroke-width="3" fill="none"/>
                <g fill="#2563eb"><circle cx="262" cy="183" r="3.2" opacity=".55"/><circle cx="240" cy="177" r="3.4" opacity=".65"/><circle cx="218" cy="154" r="3.6" opacity=".75"/><circle cx="200" cy="118" r="3.8" opacity=".85"/><circle cx="184" cy="92" r="4" opacity=".95"/><circle cx="170" cy="80" r="4.4"/></g>
                <path d="M268 166 C 244 160, 222 134, 200 100" stroke="#2563eb" stroke-width="2.2" stroke-dasharray="6 4" marker-end="url(#p10-garr)"/>
                <circle cx="138" cy="64" r="13" fill="rgba(13,148,136,.16)"/><circle cx="138" cy="64" r="7" fill="#07625b"/>
                <text x="190" y="56" font-size="14" fill="#07625b" font-weight="800">TS candidate</text>
                <text x="289" y="78" font-size="13.5" fill="#2563eb" font-weight="750" text-anchor="end">Reverse SE-GSM</text>
                <text x="244" y="206" font-size="14" fill="#1e3a8a" font-weight="700" text-anchor="middle">产物优势构象</text>
                <path d="M96 26 L160 104 L108 40 L154 86 L120 48 L142 72" stroke="#c05a3c" stroke-width="2.2" stroke-dasharray="5 4" stroke-linecap="round" stroke-linejoin="round" marker-end="url(#p10-arr)"/>
                <text x="30" y="70" font-size="14" fill="#a54b36" font-weight="750">阻尼 OptTS</text>
                <text x="158" y="240" font-size="12.5" fill="#5f6f7a" font-weight="650" text-anchor="middle">SE-GSM 主路径 · PEB 备用</text>
              </svg></div>"""

L2_SVG = """            <div class="p10-bridge"><svg viewBox="0 0 300 194" fill="none" aria-hidden="true">
              <defs>
                <marker id="p10-up" markerWidth="9" markerHeight="9" refX="4.5" refY="2" orient="auto"><path d="M1 8L4.5 1L8 8Z" fill="#07625b"/></marker>
              </defs>
              <!-- Upper layer: L2 selective DFT refinement + high-level single point -->
              <text x="20" y="25" font-size="12.5" fill="#16465c" font-weight="750">B97-3c 精修 + ωB97M-V 单点（L2）</text>
              <path d="M20 76 Q 80 34 150 46 Q 220 58 282 96" fill="none" stroke="#17526c" stroke-width="3"/>
              <circle cx="150" cy="46" r="6" fill="#17526c"/>
              <!-- Lower layer: L3 xTB geometry + r2SCAN-3c single point -->
              <text x="162" y="115" font-size="14" fill="#07625b" font-weight="750">xTB 几何</text>
              <text x="162" y="131" font-size="14" fill="#07625b" font-weight="750">+ r²SCAN-3c 单点</text>
              <path d="M20 166 Q 80 128 150 140 Q 220 150 282 178" fill="none" stroke="#0d9488" stroke-width="3" stroke-dasharray="8 5"/>
              <circle cx="150" cy="140" r="6" fill="#0d9488"/>
              <!-- Selective upgrade arrow with badge on its left -->
              <line x1="150" y1="132" x2="150" y2="60" stroke="#07625b" stroke-width="3.4" marker-end="url(#p10-up)"/>
              <rect x="34" y="95" width="108" height="30" rx="15" fill="#e7f5f1" stroke="#8ecabd" stroke-width="1.4"/>
              <text x="88" y="115" font-size="13" fill="#075c54" font-weight="750" text-anchor="middle">选择性精度升级</text>
            </svg></div>"""

NEW = f"""<section class="slide" id="p10" data-title="从 [4+3] 到 [3+2]：分级量化实现近百倍构象提速">
  <header class="page-head"><div class="eyeline">模块 03　RPH-C（分级量化计算引擎）</div><span class="p10-cred">RPH-C 核心开发与计算优化｜柯谐宁</span><h1 class="p10-h1">从 [4+3] 到 [3+2]：分级量化实现近百倍构象提速</h1></header>
  <div class="page-body">
    <div class="p10-stage">

      <div class="p10-flowcard">
        <div class="p10-flowlanes">
          <div class="p10-lane old">
            <div class="p10-lane-lbl"><b>RPH V4 架构</b><small>[4+3] → [3+2]</small></div>
            <div class="p10-fnode">CREST / GFN2<small>CENSO-LITE 全局构象搜索</small></div>
            <div class="p10-fnode">PEB 一维反向扫描<small>TS 初猜敏感</small></div>
            <div class="p10-fnode">两级 DFT 精修<small>高级别计算成本累积</small></div>
            <div class="p10-cost"><b>147.9 h</b><span>[3+2] 10 反应批次</span><span>254 项 done 资产墙钟*</span></div>
          </div>
          <div class="p10-lane new">
            <div class="p10-lane-lbl new"><b>RPH-C V5.1</b><small>分级多保真</small></div>
            <div class="p10-fnode">L4 快速采样<small>ETKDGv3 + GFN-FF</small></div>
            <div class="p10-fnode">L3 反向寻优<small>Reverse SE-GSM + xTB OptTS</small></div>
            <div class="p10-fnode">L2 选择性精修<small>DFT 验证 + 精度桥接</small></div>
            <div class="p10-cost"><b>~100×</b><span>大型底物</span><span>构象生成阶段提速</span></div>
          </div>
        </div>
        <div class="p10-prob"><b>迁移痛点</b>复杂底物采样耗时激增 · TS 收敛困难 · 多通道高级别计算成本累积</div>
      </div>

      <div class="p10-tri">
        <div class="p10-viz">
          <div class="vh"><span class="lv">L4</span><h3>构象搜索革新</h3></div>
          <div class="vbody">
            <div class="p10-bench">
              <div class="p10-bhist">历史 · 13 物种：CREST <b>55.1 h</b> → AvgFlow <b>7.2 h</b>（7.6×，折算 3.8×，已退役）</div>
              <div class="p10-bgroup">
                <div class="p10-bghd"><span class="tag">B</span>68 原子底物<i>10.4×</i></div>
                <div class="p10-brow"><span class="nm">CREST / GFN2</span><div class="bar"><i class="crest"></i></div><span class="val">13.22 h</span></div>
                <div class="p10-brow"><span class="nm">GFN-FF 路径</span><div class="bar"><i class="fast" style="width:9.7%"></i></div><span class="val hi">1.28 h</span></div>
                <div class="p10-bnote">ΔE(GFN2) +0.0037 kcal/mol · 重原子 RMSD 0.0195 Å</div>
              </div>
              <div class="p10-bgroup">
                <div class="p10-bghd"><span class="tag">C</span>138–139 原子底物<i>83–108×</i></div>
                <div class="p10-brow"><span class="nm">CREST / GFN-FF</span><div class="bar"><i class="crest open"></i><i class="tail"></i></div><span class="val">23.4 h+</span></div>
                <div class="p10-brow"><span class="nm">ETKDGv3</span><div class="bar"><i class="fast" style="width:1.1%"></i></div><span class="val hi">13–17 min</span></div>
                <div class="p10-bnote">2000 seeds · 10 核 · 按 CREST 已耗时间计的下限</div>
              </div>
              <div class="p10-paradigm"><s>轨迹遍历</s><i>↦</i><span>2000 seeds 并行嵌入</span><i>→</i><span>GFN-FF 预选</span><i>→</i><span>GFN2 系综精修</span></div>
            </div>
          </div>
          <div class="p10-bigmul"><b>~100×</b><span>大分子构象生成阶段提速（138–139 原子）</span></div>
        </div>

        <div class="p10-viz">
          <div class="vh"><span class="lv">L3</span><h3>反向路径生长与稳定寻优</h3></div>
          <div class="vbody">
            <div class="p10-tsflex">
              {img}
{L3_SVG}
            </div>
          </div>
          <div class="p10-irc"><b>23</b><span>cycles 收敛 · 唯一虚频 −332.31 cm⁻¹</span></div>
          <div class="p10-ircnote">row_052：PEB fallback + CalcAll Hessian + 阻尼 PRFO</div>
        </div>

        <div class="p10-viz">
          <div class="vh"><span class="lv">L2</span><h3>多保真精度桥接</h3></div>
          <div class="vbody">
{L2_SVG}
          </div>
          <div class="p10-budget">
            <div class="p10-bd"><b>100%</b><span>L4 / L3 全量筛查</span></div>
            <div class="p10-bd"><b>~10%</b><span>L2 关键通道精修</span></div>
            <div class="p10-bd"><b>~1%</b><span>L1 高精度锚点</span></div>
          </div>
          <div class="p10-budget-cap">分级计算预算 · 设计目标（自动分流待实现）</div>
          <div class="vfoot">不为每个物种走完全套高级别 DFT，<b>只升级高价值通道</b>；历史 [3+2] 批次 <b>10/10 双向 IRC 验真</b></div>
        </div>
      </div>

    </div>
    <div class="take take-badge"><span class="take-tag">算力破局</span><span class="take-txt"><b>柯谐宁</b>：<em class="hl-good">快速采样</em> + <em class="hl-good">反向寻优</em> + <em class="hl-good tight-r">精度桥接</em>，实现复杂底物构象生成<em class="hl-ml tight-r">近百倍提速</em>，支撑大规模反应规律建模。</span></div>
  </div>
  <footer class="page-footer"><div>RPH V5.1 · Benchmark 2026-12-11 · RPH@5562e3c　·　*147.9 h 为 [3+2] 10 反应批次 254 项 done 资产累计墙钟　·　近百倍为构象生成阶段下限估计，非全流程加速比</div><b>10/15</b></footer>
  <div class="notes">数据口径（RPH@5562e3c，2026-12-12）。一、147.9 h：本地 40_data/v5_batch/_analysis/flow_execution.md §F，v5_batch_20261209 批次 10 行 × L2/L3/L4 共 276 条 qc_asset（done 254 / failed 16 / superseded 6），总墙钟 166.09 h，其中 254 项 done 资产累计 147.85 h，失败与被取代的 18.24 h；L4 conformer_search（旧口径 CREST 引擎）占 82.06 h。这是把 V4 架构（CENSO-LITE / PEB / 两级 DFT）迁移到 [3+2] 后的首批实测，不是 [4+3] 的 254 资产；任务范围与新流程不同，不能用它和新数据直接相除。二、构象 benchmark：docs/V5_L4_ELECTRONIC_ENERGY_CALIBER.md §6.4，68 原子底物 CREST/GFN2 搜索 13.22 h，对比 CREST GFN-FF 生成 1832.3 s + GFN2 tight 精修 585 帧 2644.2 s + r²SCAN-3c 103.3 s = 1.28 h，10.4×，最低 GFN2 电子能差 +0.0037 kcal/mol、最优几何重原子 RMSD 0.0195 Å；注意这一组的快路径是 CREST/GFN-FF，不是 ETKDG。三、大底物：同文档 §6.1 与 §6.3，CREST GFN-FF iMTD-GC 在 138–139 原子底物上 23.4 h 仍未完成（row_065 50,782 帧、row_067 44,254 帧）；ETKDGv3 2000 seeds + GFN-FF 每物种 13–17 min（10 核，row_067 反应物 783.8 s、产物 836.2 s）。83–108× 是用 CREST 已消耗时间除以 13–17 min 得到的下限，只对应构象生成阶段。最低 GFN-FF 能量差为 +0.20（row_065，剔除塌陷帧）与 −1.04 kcal/mol（row_067），但两者低能构象几何不重合（最近邻重原子 RMSD 中位数 1.74 Å），CREST 未完成所以其最低能只是下界；低能盆地召回率、产物侧对比和下游 ΔE‡ 的 A/B 尚未验证。四、历史对照：docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md，13 物种 CREST 55.1 h 对 AvgFlow 7.2 h，原始 7.6×，按约 50% 有效产率约 3.8×；AvgFlow 已退役。手性专项为 350/350 accepted、0 次全局镜像救援、0 次翻转，但只覆盖两个骨架，氮中心被 gate 默认排除。五、L3：反向 SE-GSM 已从 L2 移到 L3（CHANGELOG）。row_052 的 GSM 初猜有两个虚频并塌到极小，PEB fallback + CalcAll Hessian + 阻尼 PRFO 在 23 次迭代收敛，唯一虚频 −332.31 cm⁻¹；小体系验收为环丙烷 23.7 s、15 原子 fixture 32.8 s。六、L2 与预算：V5.1 计划为继承 L3 TS 几何与 Hessian，B97-3c OptTS / Freq / IRC，再做 DFT 单点桥接（defaults.yaml 的 L2 含 r2SCAN-3c 与 wB97M-V 单点），L1 为高精度锚点；L2 10%、L1 1% 是计划中的初始覆盖率目标，计划文档写明多保真自动分流尚未实现，不要说成已落地的加速比。七、10/10 双向 IRC：本地 energetics.md §4 与 §6，10 行全部 endpoint_ok、identity_ok、端点式与成键几何通过，最终 TS 均唯一虚频（−304.94 至 −510.88 cm⁻¹）；但 row_013 与 row_027 的 L2 高级别单点不在最终验证的 TS 几何上（§5），引用这两行能量时要说明。八、贡献归属：柯谐宁为按汇报人指定标注；GitHub 提交记录不足以拆分每项算法的个人贡献比例。</div>
</section>"""

lines[s:e + 1] = NEW.split('\n')

with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write('\r\n'.join(lines))
txt = '\r\n'.join(lines)
print('ok | lines', len(lines), '| css added', len(CSS), '| 7.6× on slide body:', txt.count('7.6×'), '| 柯谐宁:', txt.count('柯谐宁'), '| 254:', txt.count('254'))
