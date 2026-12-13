"""P7 重构补丁（记录用，不可重复执行）：2026-12-13 已对 03:06 版 index2.html 应用一次。

把 P07（方法论总架构）从六层堆叠改为"前人基线 / 核心创新 / 阶段产出"三层结构，
并用 _p7_crop_figs.py 的局部特写替换整图缩放。脚本按应用前的行号断言旧结构，
在新版文件上会直接断言失败；要再改 P7 请直接编辑 index2.html。
"""
"""Rebuild P7 (方法论总架构) of index2.html: three-layer layout + focused figure crops."""
import base64, os, shutil, sys

HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'
T = os.path.join(os.environ['TEMP'], 'p7_figs')

with open(HTML, encoding='utf-8', newline='') as fh:
    lines = fh.read().split('\r\n')

# ---- locate (1-based line numbers, verified against the pre-edit file) ----
assert lines[1580].startswith('<section class="slide" id="p07"'), lines[1580][:60]
assert lines[1583].strip().startswith('<div class="p7m-matrix"><div class="p7m-lab"><b>前人工作</b>'), lines[1583][:50]
assert lines[1612].strip().startswith('<div class="p7m-loop">'), lines[1612][:50]
assert lines[1615].strip().startswith('<div class="notes">'), lines[1615][:40]
assert lines[823].startswith('.p7m-h1 {font-size:44px}'), lines[823][:40]
assert lines[864].startswith('.p7m-foot {'), lines[864][:40]
assert 'p7m' not in lines[865], lines[865][:60]

# ---- content ----
cols = [
    dict(n='01', nm='LitScout / ChemEx', img='crop1.png', src='Fan et al., JCIM 2024 · Fig. 3',
         alt='OpenChemIE 局部：反应图解析、图文指代、命名实体与反应抽取汇总为完整反应列表',
         lim='局限：单篇孤立抽取，缺溯源与纠错', t='字段溯源 + 人机审计',
         d='递归补全文献，每条数据绑定原文证据并经人机闭环复核', o='可信实验反应库'),
    dict(n='02', nm='RPH-P', img='crop2.png', src='Joung et al., Nature 2025 · Fig. 1b',
         alt='FlowER 局部：对单个基元步预测电子流弯箭', lim='局限：仅预测单条机理，缺竞争副路径',
         t='生成建议 + 守恒图文法', d='生成式电子流提议候选路径，确定性图文法校验并枚举竞争网络', o='守恒竞争机理网'),
    dict(n='03', nm='RPH-C', img='crop3.png', src='Stuyver et al., Sci. Data 2023 · Fig. 1',
         alt='Stuyver 等局部：偶极子、亲偶极体与取代基定义的自动计算化学空间',
         lim='局限：限于孤立简反应，丢弃构象与失败例', t='构象分级 + 失败留存',
         d='从复杂构象系综出发分级收敛计算，完整保留失败路径供学习', o='构象/TS/热力学库'),
    dict(n='04', nm='RPH-F', img='crop4.png', src='Reid &amp; Sigman, Nature 2019 · Fig. 1',
         alt='Reid 与 Sigman 局部：静态分子的立体、电子等物理有机描述符采集',
         lim='局限：仅看静态分子，缺反应全程演化量', t='全路径动态演化表征',
         d='统一提取反应物→TS→中间体→产物特征及键/电子变化量', o='基元步物理特征矩阵'),
    dict(n='05', nm='RPH-M', img='crop5.png', src='Jorner et al., Chem. Sci. 2021 · Fig. 2d',
         alt='Jorner 等局部：机理 DFT 与 QSRR 结合的混合模型',
         lim='局限：黑盒拟合总产率，难拆解限产原因', t='物理基线 + 残差动力学',
         d='基元步物理公式定基线、ML 学残差，经网络动力学传播并可归因', o='产率预测与限产归因'),
]
b64 = lambda name: base64.b64encode(open(os.path.join(T, name), 'rb').read()).decode('ascii')

html = ['    <div class="p7m-matrix"><div class="p7m-lab"><b>前人基线</b></div><div class="p7m-lab"><b>核心创新</b></div><div class="p7m-lab"><b>阶段产出</b></div>']
for i, c in enumerate(cols):
    last = ' last' if i == len(cols) - 1 else ''
    html += [
        f'      <div class="p7a"><div class="p7a-hd"><span class="n">{c["n"]}</span><span class="nm">{c["nm"]}</span></div>',
        f'      <div class="p7a-fig"><img src="data:image/png;base64,{b64(c["img"])}" alt="{c["alt"]}"><span class="src">{c["src"]}</span></div>',
        f'      <div class="p7a-lim">{c["lim"]}</div></div>',
        f'    <div class="p7b"><div class="p7b-t">{c["t"]}</div><div class="p7b-d">{c["d"]}</div></div>',
        f'    <div class="p7d{last}"><span>{c["o"]}</span></div>',
    ]
html += ['    ',
         '    </div>',
         '    <div class="p7m-loop"><span class="tag">验证目标</span><div class="chain">Phorbol 关键五元环构筑 <i>→</i> 湿实验验证 <i>→</i> 数据库校准 <i>→</i> 物理模型迭代</div><span class="note">下一阶段：湿实验闭环验证</span></div>']

css = """/* P7 方法论总架构：三层结构（前人基线 / 核心创新 / 阶段产出），每列一个模块 */
.p7m-h1 {font-size:44px}
.p7m-sub {margin:9px 0 0;font-size:19px;color:var(--sub);line-height:1.34}
.p7m {flex:1;min-height:0;display:flex;flex-direction:column;gap:12px}
.p7m-matrix {flex:1;min-height:0;display:grid;grid-auto-flow:column;grid-template-columns:84px repeat(5,minmax(0,1fr));grid-template-rows:minmax(0,38fr) minmax(0,43fr) minmax(0,16fr);column-gap:14px;row-gap:12px}
.p7m-lab {display:flex;flex-direction:column;justify-content:center;align-items:flex-end;padding-right:12px;border-right:1px solid var(--line);text-align:right}
.p7m-lab b {font-size:16px;font-weight:800;color:var(--teal-ink);line-height:1.2;letter-spacing:.06em;white-space:nowrap}

/* 第一层：前人基线与局限 */
.p7a {min-width:0;min-height:0;display:flex;flex-direction:column;gap:6px;background:#f4f6f6;border:1px solid #e2e7e7;border-radius:12px;padding:9px 10px 8px;overflow:hidden}
.p7a-hd {flex:none;display:flex;align-items:baseline;gap:7px}
.p7a-hd .n {font:750 13px/1 Arial,sans-serif;color:#fff;background:var(--ink);padding:4px 7px;border-radius:6px}
.p7a-hd .nm {font-size:17.5px;font-weight:800;color:var(--ink);letter-spacing:-.01em;white-space:nowrap}
.p7a-fig {position:relative;flex:1;min-height:0;background:#fff;border:1px solid #e6eeef;border-radius:8px;overflow:hidden}
.p7a-fig img {display:block;width:100%;height:100%;object-fit:contain}
.p7a-fig .src {position:absolute;top:5px;left:5px;max-width:calc(100% - 10px);overflow:hidden;font-size:12px;font-weight:750;line-height:1.3;color:#fff;background:rgba(15,36,49,.8);padding:2px 8px;border-radius:5px;white-space:nowrap}
.p7a-lim {flex:none;font-size:13.5px;line-height:1.3;font-weight:750;color:#a54b36;white-space:nowrap}

/* 第二层：核心创新 */
.p7b {min-width:0;min-height:0;display:flex;flex-direction:column;justify-content:center;gap:9px;background:#e4f3ef;border:1px solid #b6dad2;border-left:5px solid var(--teal-ink);border-radius:0 12px 12px 0;padding:12px 14px;overflow:hidden}
.p7b-t {font-size:23px;font-weight:800;color:var(--ink);line-height:1.22;letter-spacing:-.01em}
.p7b-d {font-size:15.5px;line-height:1.5;color:var(--sub)}

/* 第三层：阶段产出 */
.p7d {position:relative;min-width:0;display:flex;align-items:center;justify-content:center;text-align:center;background:#fff;border:1px solid var(--line);border-radius:12px;padding:8px 12px;overflow:hidden}
.p7d span {font-size:17.5px;font-weight:800;color:var(--ink);line-height:1.25}
.p7d:not(.last)::after {content:"";position:absolute;right:-13px;top:50%;width:12px;height:2px;background:var(--teal-ink);z-index:3}
.p7d:not(.last)::before {content:"";position:absolute;right:-14px;top:50%;transform:translateY(-50%);border-left:7px solid var(--teal-ink);border-top:5.5px solid transparent;border-bottom:5.5px solid transparent;z-index:3}

/* 底部验证闭环 */
.p7m-loop {flex:none;display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:16px;background:linear-gradient(90deg,#0f2431 0%,#133140 55%,#102b38 100%);border-radius:14px;padding:14px 24px;color:#edf7f6}
.p7m-loop .tag {font-size:15px;font-weight:800;padding:5px 12px;border-radius:8px;background:rgba(251,191,36,.16);color:#fcd34d;border:1px solid rgba(251,191,36,.45);white-space:nowrap}
.p7m-loop .chain {display:flex;align-items:center;gap:12px;font-size:20px;font-weight:750;color:#fff;white-space:nowrap}
.p7m-loop .chain i {font-style:normal;color:#5eead4;font-weight:800}
.p7m-loop .note {font-size:16px;font-weight:750;color:#cfe9e6;white-space:nowrap}
.p7m-foot {font-size:13px !important;max-width:1560px;line-height:1.3}""".split('\n')

out = lines[:823] + css + lines[865:1583] + html + lines[1613:]
k = next(i for i, l in enumerate(out) if l.strip() == '<div class="page-body"><div class="p7m">')
assert out[k + 1].strip().startswith('<div class="p7m-matrix">') and out[k + len(html)].strip().startswith('<div class="p7m-loop">') \
    and out[k + len(html) + 1].strip() == '</div></div>' and out[k + len(html) + 3].strip().startswith('<div class="notes">'), \
    [out[k + len(html) + j][:30] for j in range(0, 4)]

bak = os.path.join(T, 'index2.before_p7.html')
if not os.path.exists(bak):
    shutil.copy2(HTML, bak)
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write('\r\n'.join(out))
print('ok: lines', len(lines), '->', len(out), '| P7 section now lines', next(i for i, l in enumerate(out, 1) if 'id="p07"' in l))
