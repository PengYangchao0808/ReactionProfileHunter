# P11 RPH-F 文献图版与公式溯源

第 11 页（面向基元步骤的四维物理特征引擎）保留 F1–F4 四栏构图；三张为**原始论文真实图版**，两张为**依据原文概念/数值重绘的示意图**（均已在卡片内标注）。公式为**目标模型规范**，实现状态见第 3 节。

## 1. 图版来源

| 卡片 | 文件 | 性质 | 文献 | 获取方式 | 图号 / 裁剪 |
| --- | --- | --- | --- | --- | --- |
| F1 电子与局部化学 | （内嵌 SVG） | **示意重绘**：硝酮与缺电子 / 富电子亲偶极体的交叉 HOMO–LUMO 匹配 | *Intramolecular cycloaddition of nitrones in total synthesis of natural products*, **Nat. Prod. Rep. 2025**, DOI 10.1039/D4NP00062E | RSC 全文与图 CDN 均 403，Europe PMC 无开放存档；**未取得原图**，故按原文 Fig. 1a–b 概念重绘并标注"示意，能级非定量" | — |
| F2 构象与预组织 | `tsens_figure4.jpg` | **原图**：TSa / TSb 重优化构象按托品烷骨架 RMSD 叠合，分 up / down 构象簇 | *Overcoming the Pitfalls of Computing Reaction Selectivity from Ensembles of Transition States*, **J. Phys. Chem. Lett. 2024**（PMC11284845） | Europe PMC `fulltextRepo` 文件接口 | Fig. 4，裁取面板 c / d（像素 y 262–883） |
| F2 构象与预组织 | （内嵌 SVG） | 布居权重柱状图 + wₘ / k_eff 公式（自绘） | 系综方法：Pracht, Bohle & Grimme, *PCCP* **2020**, 22, 7169–7192，DOI 10.1039/C9CP06869D（仅引用） | — | 明确标注"通量 ∝ wₘ·kₘ，非仅看低能" |
| F3 能垒与 TS 几何 | `dist_fig1.jpg` | **原图**：硝酮环加成的畸变–相互作用能分解（含 TS 插图，两根正在形成键） | *Predicting reactivity for bioorthogonal cycloadditions involving nitrones*, **RSC Adv. 2020**, 10, 29306–29310，DOI 10.1039/D0RA05092J（PMC9055992，OA） | Europe PMC `fulltextRepo` | Fig. 1（未裁） |
| F3 能垒与 TS 几何 | `dist_fig2.jpg` | **原图**：TS 中 C–O / C–C 键长随畸变能变化（成键异步性） | 同上 | 同上 | Fig. 2，裁取面板 A（像素 y 0–420） |
| F4 竞争路径分流 | （内嵌 SVG） | **依据原文数值重绘**：三条竞争路径能垒图 | Krenske, Houk et al., *Causation in a Cascade: The Origins of Selectivities in Intramolecular Nitrone Cycloadditions*, **JACS 2012**, 134, 12010–12015（PMC3413729） | NCBI efetch 取得全文 XML（`krenske_2012_pmc_fulltext.xml`）；图片文件在 PMC / Europe PMC 全部被拦截，**未取得原图** | — |

### F4 数值的原文核对（逐句）

- "The M06-2X activation energies lie within the range **21.0–24.5 kcal/mol**."
- "The activation energy for formation of 4 (**TS-4, ΔG‡ = 21.0 kcal/mol**) is **2.2** kcal/mol smaller than that for formation of 6, and **3.5** kcal/mol smaller than for 5." → TS-6 = 23.2，TS-5 = 24.5。
- "These values correspond to a **96:0:3** ratio of 4:5:6 under kinetic control at **50 °C**."
- 能量参考态（Fig. 2 caption）："Activation energies (in kcal/mol) are calculated **with respect to the nitrone 3**"，M06-2X 气相为粗体，溶液相（甲醇 / 氯苯，CPCM）在方括号内。
- ⚠ 原文另有 **23.4 kcal/mol**，属 (+)-6 出发的**消旋化路径**（9/10′/3′），**不是**三条环加成路径之一；页面上未使用该值。

## 2. 页面公式（目标模型规范）

| 块 | 公式 | 说明 |
| --- | --- | --- |
| ① 前体活化 | η̂_act = σ[ f_θa(x_F1, x_F2, z) ] | sigmoid 保证 0–1；直接投入硝酮且无额外活化步骤时 η_act ≡ 1；兼容 DIRECT / OXIDATION / CONDENSATION |
| ② 基元速率 | ΔĜ‡_{i,m} = ΔG‡_{i,m,QC} + δ_θ(x_F1, x_F2, x_F3, z)；k̂_i = (k_BT/h) Σₘ wₘ κ_{i,m} exp(−ΔĜ‡_{i,m}/RT) | QC 物理基线 + 实验残差，经构象系综加权；框架依据 Jorner et al., *Chem. Sci.* 2021, 12, 1163, Fig. 2d（DOI 10.1039/D0SC04896H） |
| ③ 竞争通量 | p_i = k̂_i / Σ_j k̂_j；dr = k̂_major/k̂_minor = exp(ΔΔĜ‡_eff/RT) | 适用于自共同物种出发的平行、不可逆、同级竞争；F4 只组织路径间相对特征并约束残差，**不重复计入**已在速率中的能垒差 |
| ERDF 耦合 | Ŷ_iso ≈ η̂_act × v̂_target/(v̂_target + Σ v̂_side) × η̂_rec | 与 P04 一致的有效简化耗散模型 |

## 3. 实现状态核查（`50_code/rph/rph_ml/`，2026-12-12）

- `rph_ml.baselines` 当前实现 **B0–B3 产率基线**：B0 均值、B1 仅标签、B2 本征特征、**B3 = B2 + 条件残差 Ridge**（`residual = y_train − intrinsic_oof`，`pipeline.fit(C, residual)`）。
- **未实现**：sigmoid 有界活化效率模型；以 QC 活化自由能为基线的 δ_θ 残差校正；构象系综加权的 Eyring 有效速率；由速率归一化得到 p_i / dr。这些属于路线图 M2/M3（`docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md`：可微动力学与 Agent 为并行契约工作）。
- 页面已如实标注：上述公式为目标规范；RPH-F 只做描述符提取、系综统计与路径相对特征，不执行 ML 拟合；未经独立实验信息（转化率、粗产率、副产物、dr）约束的通道效率为**有效隐变量**，不得声称由分离产率唯一反演。


## 4. 2026-12-13 改版记录：零公式三段式大卡

- 删除下方三分之一的 `① 前体活化 / ② 基元速率 / ③ 竞争通量分配` 三张公式卡、`ERDF 耦合` 方程条与右下角实现状态灰字说明（全部留给 P12 RPH-M）。第 2 节的公式表保留为溯源记录，**页面上已不再出现任何公式**。
- 卡内公式同步清零：F2 柱状图上方的玻尔兹曼权重与有效速率式、`通量 ∝ wₘ·kₘ` 改为中文标注"多构象共同贡献，非仅看最低能"；F3 删除 `ΔG‡ / ΔG / Δr‡` 改为"活化能垒 / 自由能变 / 成键异步性"；F4 删除 `ΔΔG‡ / dr` 与 96:3:0 推导式，图注改为"主路径能垒最低 2.2 kcal/mol → 主副路径分流比约 96 : 3"（数值仍来自 JACS 2012 原文，见第 1 节核对）；F1 删除 `qᵢ / BOᵢⱼ` 与卡片右上角 `x_F1…x_F4`。
- F3 删除右侧 C–O / C–C 键长散点小图（原 `dist_fig2.jpg`，文件保留在目录中），仅保留畸变–相互作用能分解图并放大撑满。
- 卡片改为四张纵贯全页的三段式对齐大卡：上段图示（298px）/ 中段纯中文特征（150px）/ 下段"计算来源 + 理论来源"浅底徽章（151px），四卡三段严格齐平。DOI 全部移出卡片，收归页脚一行。
- 新增"计算来源"行明确与上下游衔接：F1 ← RPH-C L2 单点波函数；F2 ← RPH-C L4 构象系综；F3 ← RPH-C L3/L2 验真 TS；F4 ← RPH-P 竞争网络 + RPH-C 多路径。

## 5. 2026-12-13 排版优化记录：等宽等高四栏（仅重排，不改特征定义与配色）

- 网格：左右边距 64 px，四列 433 px、列间距 20 px；图域 401×513 px（占卡片 67.7%），内容包络覆盖率 F1 97.0% / F2 99.6% / F3 98.4% / F4 89.6%；图内字号 20–24 px，特征标签 26 px，来源 20 px。只保留外卡细边框与顶部彩色识别线。
- F1：两种 FMO 电子需求模式改为上下排列（示意重绘，能级只表示定性关系，非定量）。
- F2：去掉两个内框。上部为 *J. Phys. Chem. Lett.* 2024 Fig. 4 面板 d 原图（`tsens_figure4.jpg` 像素 y 606–883，up / down cluster）；“RPH-C L4 实测：2,272 个构象”取自 `40_data/v5_batch/v5_batch_20261209.tar.gz` 的 `rows/row_003/runs/L4/qc_asset.v1.json`（sp_row_003_1，CREST 6.1.1 / GFN2-xTB，n_conformers = 2272；产物 sp_row_003_product 为 1570）。归档只保留最低能构象（conf_0001）的几何与 HF-3c 单点，`crest_conformers.xyz` / `crest.energies` 未入库，本地也没有逐构象能量，因此下方权重柱状图为**示意**，图中已标注“非实测布居”。
- F3：Europe PMC 的 PDF 接口返回 403，没有矢量版本，保留 727×624 px 原图并另加 22 px 中文图例；图例沿用原文定义（电子能），未改写为自由能。
- F4：矢量重绘，纵轴 G 0–27 kcal/mol；三条能垒 21.0 / 23.2 / 24.5 kcal/mol 与能垒差 2.2 / 3.5 均为第 1 节核对过的原文数值；曲线形状与产物能级仅为示意（原文未给出三支产物能级）。
- 脚本：`_p11v2_rebuild.py`（幂等，图域高度由实测给出）。实渲染：`slide11_render_1920x1080.png`、`slide11_render_1280x720.png`。
