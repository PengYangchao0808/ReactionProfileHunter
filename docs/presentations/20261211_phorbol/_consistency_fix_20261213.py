"""全稿一致性修正（记录用，不可重复执行）：2026-12-13 已对 index2.html 应用一次。

P13 / P11 讲者备注中指向已不存在内容的句子、P7 模块 01 标签补上代号 RPH-E、
P7 备注中 RPH-C 状态与 P10 对齐；并把 P13 subgrid CSS 块带入的 5 个裸 LF 规范化回 CRLF。
（P7 页脚 .p7m-foot 的 max-width 1600→1660px 为同批的手工单行修改。）
"""
"""Cross-page consistency fixes (2026-12-13): four exact-string replacements with single-occurrence asserts.

1) P13 speaker notes: the right-hand structure column no longer exists (funnel + ChemDraw slot now).
2) P11 speaker notes: stale reference to "three equations below" (there are none on the page).
3) P7 module 01 header: use the module code RPH-E like columns 02-05 and the P8 eyebrow.
4) P7 speaker notes: RPH-C status line synced with what P10 now documents (L4/L3 measured, L2 scheduling pending).
"""
HTML = r'E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol\index2.html'
with open(HTML, encoding='utf-8', newline='') as fh:
    t = fh.read()

PAIRS = [
    # 1) P13 notes
    ('右列四个结构都是真实的：第一层是规则文件里验证过的硝酮加乙烯，第二层是 real_nitrone_001 的产物，第四层是 Phorbol 骨架。',
     '右下现在是三级定性漏斗加一个 ChemDraw 插图预留位，插图尚未绘制：计划画底物 → 分子内 [3+2] 环化 → Phorbol 5/7/6/3 骨架，'
     '骨架参考 Kawamura et al., Nature 2016，验证例 real_nitrone_001（DOI 10.1039/b800840j）。'),
    # 2) P11 notes
    ('下方三个关系式是目标模型规范：活化效率用 sigmoid 保证有界，基元速率只校正量化物理基线的残差再经系综加权，竞争通量由有效速率归一化得到，F4 不能重复计入已经在速率里的能垒差。',
     '目标模型有三条规范：活化效率用 sigmoid 保证有界，基元速率只校正量化物理基线的残差再经系综加权，竞争通量由有效速率归一化得到；'
     'F4 不能重复计入已经体现在速率里的能垒差。分步耦合的总产率公式在 P12。'),
    # 3) P7 header label for module 01
    ('<span class="nm">LitScout / ChemEx</span>', '<span class="nm">RPH-E · LitScout / ChemEx</span>'),
    # 4) P7 notes status line for RPH-C
    ('RPH-C 新版分级流程重构中，',
     'RPH-C 的 L4 快速采样与 L3 反向寻优已有实测、L2 多保真自动分流仍在重构（口径见 P10 备注），'),
]
for old, new in PAIRS:
    assert t.count(old) == 1, (old[:40], t.count(old))
    t = t.replace(old, new)
# normalise the 5 bare LFs introduced with the P13 subgrid CSS block back to the file's CRLF convention
assert t.count('\r\n') == t.count('\n') - 5, (t.count('\r\n'), t.count('\n'))
t = t.replace('\r\n', '\n').replace('\n', '\r\n')
assert '\r\n' in t and t.count('\r\n') == t.count('\n'), 'line endings must stay CRLF-only'
with open(HTML, 'w', encoding='utf-8', newline='') as fh:
    fh.write(t)
print('ok: 4 consistency fixes applied')
