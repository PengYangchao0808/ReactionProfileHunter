# P09 RPH-P 真实网络溯源

第 09 页（RPH-P：从实验反应事实到守恒的竞争反应网络）上的全部化学结构与网络均由 **RPH-P Minimal V1.0 对一条真实记录在本机编译**得到，未手工绘制任何结构或反应。

## 1. 输入记录

| 项 | 值 |
| --- | --- |
| 记录 ID | `real_nitrone_001`（ChemEx 审核记录） |
| 来源工作簿 | `40_data/datasets/[3+2]dataset-20261130.xlsx`（50 行 → 19 对独立结构；分类：直接分子内 29 行 / 需活化 18 行 / 超范围 3 行） |
| 记录构建脚本 | `50_code/rph/scripts/v5/build_rph_p_real_dataset.py` |
| 文献 | DOI 10.1039/b800840j，分子内硝酮 [3+2] 环加成 |
| 条件 | 75 °C · 甲苯 · 0.1 M · Et₃N 1.1 eq · 过夜 |
| 底物（活性物种 `sp_75930bf5e2ec`） | `COc1ccc(COCC/C=C\CCCC2=[N+]([O-])[C@@H](c3ccccc3)CO2)cc1` |
| 观测产物（explain 模式） | `COc1ccc(COCC[C@@H]2ON3[C@H](c4ccccc4)CO[C@]34CCC[C@H]24)cc1`（连通性 = `identity` 区域取向；产率 / dr 未报告） |

## 2. 编译过程（全部在临时目录执行，未写入任何研究数据根目录）

```
records = build_rph_p_real_dataset.py --workbook "[3+2]dataset-20261130.xlsx"
rph-p inspect  real_nitrone_001.rph_p_record.v1.json --mode explain   → NEEDS_COMPLETION (MISSING_ROLE: 分子内案例未单独声明 dipolarophile)
rph-p transform real_nitrone_001.rph_p_record.v1.json --mode explain  → activation_mode=DIRECT, rule=direct_active_species, candidates=2
api.run_record(record, mode="explain")  → status READY, core_graph 2 species / 2 steps / 2 paths, validation valid, projected
api.run_record(record, mode="predict")  → status READY, core_graph 3 species / 4 steps / 4 paths, validation valid, projected   ← 页面采用
```

环境：`E:\Anaconda\python.exe`（RDKit 2026.03.3 · NetworkX · Pydantic），`50_code/rph` 直接以 `sys.path` 导入。

## 3. 真实编译输出（已归档于 `assets/literature/rphp_real_nitrone_001/`）

| 文件 | 内容 |
| --- | --- |
| `real_nitrone_001.rph_p_record.v1.json` | 输入记录 |
| `core_graph.json` | 核心图：3 物种、4 基元步、4 路径，含原子级 `bond_changes`（form / change_order）与 `charge_changes`；`coverage.complete = true`，`enumerated_paths = 4` |
| `dissipation.json` | 外围耗散边 4 条（规则 `peripheral_dissipation_v1`）：δ1 活性物种水解、δ2 非核心竞争（**HYPOTHETICAL_EDGE**，无结构证据）；δ3 产物降解、δ4 逆过程（**EFFECTIVE_CHANNEL**，有结构证据） |
| `completed_graph.json` | 完整图：8 个 reaction（4 core_cycloaddition + 4 dissipation）、`compute_spec.v1`、`feature_spec.v1`、`model_spec.v1` |
| `validation.json` | 图验证结果（valid = true） |
| `slide09_render_1920x1080.png` | 页面实渲染截图 |

### 4 条候选基元反应（predict 模式）

| 编号 | regio | 面 | 成键（原子索引，来自真实 bond_changes） | 产物 | kind | g |
| --- | --- | --- | --- | --- | --- | --- |
| e₁ | identity | re | O17–C10，Cα15–C11 | `sp_7129082b3c40`（**观测产物连通性**） | main | 1 |
| e₂ | identity | si | 同上 | `sp_7129082b3c40` | stereo_branch | 1 |
| e₃ | swapped | re | O17–C11，Cα15–C10 | `sp_6d55b1250d5b`（竞争区域异构体） | main | 1 |
| e₄ | swapped | si | 同上 | `sp_6d55b1250d5b` | stereo_branch | 1 |

所有基元步同时将 C16=N15 与 C10=C11 降为单键，并将 N16⁺ / O17⁻ 电荷淬灭。产物立体化学在编译阶段**刻意留空**，re/si 的相对优劣交由下游 RPH-C 的 TS 搜索判定。

### 模型规范（`model_spec.v1`，页面原样引用）

`Y_base = P_target · exp(−(L1+L2+L3))`，`P_target = Σᵢ gᵢ · exp(−β ΔG‡ᵢ)`（4 条路径并行竞争分母集，`parallel_competition_assumed = true`）；Stage 1 损失项被掩码（直接活化闭合生成损失），Stage 2 损失项 ACTIVE_SPECIES_LOSS / NON_CORE_COMPETITION，Stage 3 损失项 PRODUCT_DEGRADATION / REVERSE_PROCESS。

### 计算规范（`compute_spec.v1`）

每条路径 → `FULL_CORE_PES`：`peb_scan`（独立进攻初猜）→ `ts_opt`（每条进攻路径一个 TS）→ `frequency`（唯一虚频）→ `irc`（双向端点身份）。

## 4. 渲染脚本（可重复）

| 脚本 | 作用 | 输出 |
| --- | --- | --- |
| `rph_p_species_render.py`（deck 根目录） | 用 RDKit 渲染三个真实物种；高亮偶极子 O/N/Cα 与亲偶极体；在底物上以虚线叠画 identity / swapped 两种成键（取自真实 `bond_changes`） | `rphp_real_nitrone_001_active_species.svg`、`_p_identity.svg`、`_p_swapped.svg` 及 `_compact` 版 |
| `rph_p_network_svg.py`（deck 根目录） | **数据驱动**：读取 `completed_graph.json` / `dissipation.json` 的 reactants / products 关系自动布线，生成物种–反应二分图 | `rphp_real_nitrone_001_petri.svg`（1768×336） |

复现：`python rph_p_species_render.py <run_predict_dir> <assets/literature> [preview_dir]` → `python rph_p_network_svg.py <run_predict_dir> <assets/literature> <out.svg>`。

## 5. 方法来源状态（与页面一致，依据 `docs/RPH_PREPARATION_V3_ACCEPTANCE.md`）

| 方法 | 文献 | 状态 |
| --- | --- | --- |
| FlowER | Joung et al., *Nature* 2025, 645, 115–123（10.1038/s41586-025-09426-9） | 适配器验证——仅合成 SN2 上验证 Bookkeeper 单电子箭头 / FlowER 净矩阵编辑 / 显式原子回放一致 |
| SynKit | Phan et al., *J. Chem. Inf. Model.* 2025, 65, 13012–13019（10.1021/acs.jcim.5c02123） | 计划集成——wheel 本地验证未完成，当前共价重写后端为 RDKit |
| Chemical Petri Net | 项目 `rph_preparation/network.py`（稀疏 Petri 网操作） | 已实现 |
| Chemoton 2.0 | *J. Chem. Theory Comput.* 2022, 18, 5393 | 方法论参照（未集成） |

## 6. 真实进度口径

- 首批 19 条归档硝酮记录：直接规则 `nitrone_3_2_direct` 验证 **11 条**（产物连通性全部匹配，立体化学完全兼容 7/11）；5 条需前体活化规则（O-硅基肟、羟胺缩合、硝基还原、苯胺氧化）；3 条待复核（记录为胺 N-氧化物但计量不一致 / 无可重建烯烃）。
- 本记录 4 条候选路径**编译通过并通过图验证**；这不等于已完成量化计算与实验验证。
- 页面明确区分：守恒约束只拒绝元素/电荷不守恒的候选，不保证机理物理必然成立（物理可行性由 RPH-C 验证）；等价折叠仅对严格等价者执行（本例 g = 1，endo/exo 不默认等价）；分离回收 η_rec 属实验观测模型，不是基元反应。
