# P07 前人工作原图资源溯源

本目录为 PPT 第 07 页（从前沿算法到真实合成：构建机制驱动的自动化科研闭环）"前人工作 / Foundation" 层引用的原始文献图。
所有图片均从原始论文（出版社 OA、Europe PMC 开放存档或作者 arXiv 版本）提取，保持作者原始配色与内容，未重绘、未篡改；仅做裁切与等比降采样（列宽 ≈ 322 px，采样至 900 px 宽以保证 2.8× 清晰度）。

## 主图（每模块一张）

| 模块 | 文件 | 文献 | DOI | 来源与提取方式 | 图号 / 裁剪范围 |
| --- | --- | --- | --- | --- | --- |
| 01 LitScout / ChemEx | `openchemie_2024_fig3.png` | Fan, A.; ...; Coley, C. W. OpenChemIE: An Information Extraction Toolkit for Chemistry Literature. *J. Chem. Inf. Model.* **2024**. | 10.1021/acs.jcim.4c00572 | arXiv 2404.01462v1（ACS 直链 403，Europe PMC 未收录）；PyMuPDF 300 DPI 渲染 p.8 | Fig. 3 · PDF 坐标 (74, 70)–(538, 328) pt。内容：Figures / Texts / Tables → 各模态模型（MolDetect、RxnScribe、MolCoref、ChemNER、ChemRxnExtractor、Table Parsing）→ R-group Resolution / Reaction Condition Alignment → Complete Reaction List |
| 02 RPH-P | `flower_2025_fig1ab.png` | Joung, J. C.; ...; Coley, C. W. Electron flow matching for generative reaction mechanism prediction. *Nature* **2025**, *645*, 115–123. | 10.1038/s41586-025-09426-9 | arXiv 2502.12979v1（Nature 直链返回非 PDF）；PyMuPDF 300 DPI 渲染 p.4 | Fig. 1a–b · PDF 坐标 (125, 82)–(498, 326) pt。(a) 一维化学空间中的电子流表示；(b) 键电子矩阵经 Flow matching 与 Electron conservation 的 Arrow pushing prediction |
| 03 RPH-C | `stuyver_2023_fig1.png` | Stuyver, J.; Jorner, K.; Coley, C. W. Reaction profiles for quantum chemistry-computed [3 + 2] cycloaddition reactions. *Sci. Data* **2023**, *10*, 66. | 10.1038/s41597-023-01977-8 | 出版社 OA PDF（nature.com，Europe PMC PMC9892576 同版）；PyMuPDF 300 DPI 渲染 p.2 | Fig. 1 · PDF 坐标 (99, 99)–(555, 530) pt。(a) allyl-type / propargyl-allenyl-type / cyclic dipoles 与 dipolarophiles 搜索空间及 R₁/R₂/R₃ 定义；(b)(c)(d) ΔG‡、ΔG_r 分布与二维核密度 |
| 04 RPH-F | `sigman_2019_fig1.jpg` | Reid, J. P.; Sigman, M. S. Holistic prediction of enantioselectivity in asymmetric catalysis. *Nature* **2019**, *571*, 343–348. | 10.1038/s41586-019-1384-z | Springer Nature 媒体 CDN（`media.springernature.com/.../41586_2019_1384_Fig1_HTML`，2144×1294） | Fig. 1（未裁切，降采样至 900 px）。(a) 模式迁移目标；(b) 数据收集 → 多类描述符（Σ Steric / Electronic / Hybrid / Categorical，313 参数）→ 回归分析 → 预测平台 |
| 05 RPH-M | `jorner_2021_fig2d.png`（另存全图 `jorner_2021_fig2_full.png`） | Jorner, K.; ...; Norrby, P.-O. Machine learning meets mechanistic modelling for accurate prediction of experimental activation energies. *Chem. Sci.* **2021**, *12*, 1163–1175. | 10.1039/D0SC04896H | Europe PMC `fulltextRepo` 文件接口（PMC9528810，RSC 与 Europe PMC bin 均 403），原图 734×349 | Fig. 2d · 像素 (362, 144)–(734, 349)。Hybrid models（This work）：Mechanistic DFT + QSRR（TS charge / Sterics / DFT barrier / Electrophilicity） |

## 辅助引用（仅文字，未提取图片）

| 模块 | 辅助文献 | 说明 |
| --- | --- | --- |
| 01 | Qian, Y. et al. MolScribe. *J. Chem. Inf. Model.* **2023**, *63*, 1925–1934. DOI 10.1021/acs.jcim.2c01480 | OpenChemIE 底层分子识别模型（图中标注 MolScribe, Qian et al. 2022） |
| 02 | SynKit. *J. Chem. Inf. Model.* **2025**, *65*, 13012–13019. DOI 10.1021/acs.jcim.5c02123；Chemoton 2.0. *J. Chem. Theory Comput.* **2022**, *18*, 5393 | 确定性反应图文法与自主反应网络探索的方法论参照（条目按用户提供的索引著录，本次未单独抓取原文核对） |
| 03 | Zimmerman, P. M. Single-ended transition state finding with the growing string method. *J. Comput. Chem.* **2015**. DOI 10.1002/jcc.23833；Grimme 等 CREST / GFN-FF | 产物端驱动 TS 搜索与构象系综计算方法 |
| 04 | Zahrt, A. F. et al. Prediction of higher-selectivity catalysts by computer-driven workflow and machine learning. *Science* **2019**. PMC6417887 | 三维立体描述符与 ML 催化剂预测 |
| 05 | Uncertainty-Aware First-Principles Exploration of Chemical Reaction Networks. **2024**. PMC11163430 | 反应网络探索、微观动力学与不确定性传播 |

## 真实性与状态说明（与页面一致）

- 五个模块的底层算法均非本项目原创；页面明确标注为"前人工作"，本项目贡献以"从 … → …"表述为在既有能力之上的重新组织与扩展。
- 模块状态标签依据现有记录：RPH-E 试点已跑通；RPH-P 首批 11/19 自动编译就绪；RPH-C 新版分级流程重构中；RPH-F 小批量试跑导出；RPH-M 三段耦合为待验证建模设计。不宣称反应空间全覆盖。
- 底部 Phorbol 关键五元环构筑为**验证目标**，湿实验闭环尚未完成，页面已明确标注。
- 宏观产率通常不足以唯一确定每个基元步残差，后续需结合动力学数据、副产物比例与物理先验约束。
