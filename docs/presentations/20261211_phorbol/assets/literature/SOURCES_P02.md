# P02 原创文献图资源溯源

本目录为 PPT 第 02 页（直接产率预测：从受控化学空间到真实合成）引用的原始文献图。
所有图片保持作者原始配色与比例，未重绘、未篡改数据；仅做裁切以去除页眉/相邻面板。

## 1. Ahneman et al., *Science* 2018

- **文献**：Ahneman, D. T.; Estrada, J. G.; Lin, S.; Dreher, S. D.; Doyle, A. G. Predicting reaction performance in C–N cross-coupling using machine learning. *Science* **2018**, *360*, 186–190.
- **DOI**：10.1126/science.aar5169
- **原始 PDF**：https://doyle.chem.ucla.edu/wp-content/uploads/2020/07/43-Predicting-Reaction-Performance-in-C-N-Cross-Coupling-Using-Machine-Learning.pdf
- **本地归档**：`ahneman_science_2018.pdf`（835,719 bytes）

| 文件 | 图号 | PDF 页 | 提取范围（300 DPI 像素） | 内容 |
| --- | --- | --- | --- | --- |
| `ahneman_science_2018_fig1a.png` | Fig. 1A | p. 2 | x 686–2332, y 178–976（底部再裁去 16 px 相邻 B 面板边角） | Buchwald–Hartwig 胺化反应式 + 受控实验矩阵（Aryl Halides 15 / Additives 23 / Pd Catalysts 4 / Bases 3；MTBD、BTMG、P₂Et） |
| `ahneman_science_2018_fig2a_rf.png` | Fig. 2A（右下角 Random Forest 面板） | p. 3 | x 999–1388, y 570–951 | 测试集 Observed vs Predicted 散点，原图标注 **R² = 0.92, RMSE = 7.8**，含 Loess 拟合与 y = x 虚线，保留 x 轴刻度 −25…100 |

**原文核对要点**（来自 PDF 正文）：
- 反应规模：“15 aryl halides, 4 Buchwald ligands, 3 bases, and 23 isoxazole additives generated a total of **4608 reactions (including controls)**”。
- 随机森林性能：“test-set root mean square error (RMSE) for the random forest model was **7.8%**, with a coefficient of determination **R² value of 0.92**”。
- ⚠ 注意：Fig. 2A 随机森林对应 **R² = 0.92**，不得标注为 0.950（该值属 BERT 类模型）。

## 2. Schwaller et al., *Mach. Learn.: Sci. Technol.* 2021

- **文献**：Schwaller, P.; Vaucher, A. C.; Laino, T.; Reymond, J.-L. Prediction of chemical reaction yields using deep learning. *Mach. Learn.: Sci. Technol.* **2021**, *2*, 015016.
- **DOI**：10.1088/2632-2153/abc81d
- **作者官方项目主页**：https://rxn4chemistry.github.io/rxn_yields/
- **作者代码与数据仓库**：https://github.com/rxn4chemistry/rxn_yields

| 文件 | 图/表 | 原始下载地址 | 原始尺寸 | 内容 |
| --- | --- | --- | --- | --- |
| `schwaller_mlst_2021_uspto_tmap.jpg` | 项目主页 TMAP 图 | https://rxn4chemistry.github.io/rxn_yields/images/tmaps_uspto.jpg | 1820 × 1229 | USPTO 反应化学空间 TMAP：上排克级、下排亚克级；含反应超类、报告产率（0–1 色标）、局部化学邻域放大、克级/亚克级产率分布直方图。**未裁切，保持原分辨率。** |
| `schwaller_mlst_2021_uspto_table.jpg` | Table 3（项目主页导出） | https://rxn4chemistry.github.io/rxn_yields/images/uspto.jpg | 1082 × 465 | USPTO 克级 / 亚克级 R²：random split 0.117 / 0.195；time split 0.095 / 0.142；random split (smoothed) 0.277 / 0.388；randomized yields 0.0 / 0.0 |

**原文核对要点**：
- 模型为 **Yield-BERT**；数据为 **USPTO 多类反应**（非 Suzuki–Miyaura 子集）。
- 页面重点数字：**R² = 0.117**（原始克级 USPTO，随机划分）与 **R² = 0.277**（产率平滑后克级 USPTO，随机划分）。
- 亚克级对应 0.195 / 0.388；随机打乱产率对照为 0.0，说明信号并非偶然。

## 3. 备用证据（未上屏，导师追问时口头引用）

Saebi et al., *Chem. Sci.* 2023, 14, 4997–5005. DOI 10.1039/D2SC06041H —— Tables 1–2：同为 Buchwald–Hartwig 反应，HTE vs 真实电子实验记录（ELN）的 R²：RF 0.913 → 0.266；BERT 0.951 → −0.006；YieldGNN 0.961 → −0.112。该对比控制了反应家族与模型类型，更能说明真实数据环境下的预测困难。

## 4. 2026-12-12 下半区收口记录

- 左右分界线对齐到同一 Y：两栏上部主图区固定高度 372px，图注固定高度，底栏 `flex:1` 等高。
- 左栏 Fig. 2A 散点图按底栏高度撑满（≈220px 高）；右侧指标改为"1 主 + 2 次"：`R² = 0.920`（40px，#0F6E56）为主锚点，`RMSE 7.8%` 与 `4,608`（24px，#0F172A）双列并排。
- 右栏 `0.117` / `0.277` 放大至 36px（#B4431E），与左侧主 KPI 同级视觉重量。
- **Table 3 由原生 HTML 三线表替代原截图**：四个数值逐格转录自作者项目主页 `schwaller_mlst_2021_uspto_table.jpg`（random split 0.117 / 0.195；time split 0.095 / 0.142；random split (smoothed) 0.277 / 0.388；randomized yields 0.0 / 0.0），克级列的 0.117 与 0.277 加粗并套浅底以联动左侧大数字。原截图文件保留在目录中作为核对依据。
- 图注统一 13px（#4B5563）。

## 5. 2026-12-12 P02 下半区对齐与可读性重构

- 上图容器 `.p2-top` 由 `372px` 压缩至 `342px`（-8.1%，释放 30px 垂直空间），右图 TMAP 裁紧上下纯白边（未裁剪任何图元或文字）。
- 下半区锁定四块上下齐平（1920×1080 画布下四块均精确占据 `y = 638..897px`，高度 `259px`）：左栏 `auto : 1fr`（散点图满高 + 绿 KPI 撑满剩余宽度），右栏 `38fr : 62fr`（红 KPI 靠拢表格 + Table 3 拉宽拉高撑满容器）。
- 左右 KPI 统一为严格镜像的 `55fr / 1px / 45fr` 上主下辅结构：`R² = 0.920`（`#15803D`，`58px`）与 `R² = 0.117`（`#B91C1C`，`58px`）同字号同基线对撞；`RMSE 7.8%` / `4,608`（`#111827`，`34px`）与 `R² = 0.277`（`#B91C1C`，`34px`）同字号同基线，中线对齐于同一 Y。
- 按 1920×1080（1280px 基准 × 1.5）统一抬升小字并加深灰度：中缝图注 `19px`（`#374151`）、KPI 标签 `19–19.5px`（`#4B5563`）、Table 3 单元格 `20.5px`（含 `0.117`/`0.277` 两行淡红高亮与克级红字）、表注 `18px`。
- 底部“研究切入点”升级为深绿实底标签 + 左侧竖线浅绿底条（`27px`），免责声明精简为 `* 仅表本研究方向，非上述两文结论` 并下移合并至页脚 `02/15` 左侧。
