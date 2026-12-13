"""P7 文献图聚焦裁剪：从 assets/literature 的高分辨率原图裁出 16:10 局部特写，供 index2.html 的 P07 内嵌。

用法：python _p7_crop_figs.py
输出：assets/literature/p7_crop0N_*.png（原生分辨率，不放大；不足 16:10 的部分以白边补齐）。
2026-12-13 P7 重构时建立；裁剪框以原图宽高的比例给出，改框后重跑即可。
"""
import os
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
LIT = os.path.join(HERE, 'assets', 'literature')

# (源文件, 裁剪框 x0,y0,x1,y1 占原图比例, 输出名, 需要用邻近背景盖掉的残字框或 None)
JOBS = [
    ('openchemie_2024_fig3.png', (0.300, 0.165, 1.000, 0.735), 'p7_crop01_openchemie_fig3.png', None),
    ('flower_2025_fig1ab.png',   (0.015, 0.490, 0.232, 0.638), 'p7_crop02_flower_fig1b.png', None),
    ('stuyver_2023_fig1.png',    (0.205, 0.390, 0.815, 0.775), 'p7_crop03_stuyver_fig1.png', None),
    ('sigman_2019_fig1.jpg',     (0.500, 0.235, 0.880, 0.665), 'p7_crop04_sigman_fig1.png', (0, 130, 26, 178)),
    ('jorner_2021_fig2d.png',    (0.055, 0.165, 0.965, 0.975), 'p7_crop05_jorner_fig2d.png', None),
]

for src, (x0, y0, x1, y1), name, patch in JOBS:
    im = Image.open(os.path.join(LIT, src)).convert('RGB')
    w, h = im.size
    c = im.crop((round(w * x0), round(h * y0), round(w * x1), round(h * y1)))
    if patch:
        bg = c.getpixel((min(patch[2] + 12, c.width - 1), patch[3] // 2))
        ImageDraw.Draw(c).rectangle(patch, fill=bg)
    cw = max(c.width, round(c.height * 1.6))
    ch = round(cw / 1.6)
    canvas = Image.new('RGB', (cw, ch), 'white')
    canvas.paste(c, ((cw - c.width) // 2, (ch - c.height) // 2))
    out = os.path.join(LIT, name)
    canvas.save(out, optimize=True)
    print(name, 'crop', c.size, '->', canvas.size)
