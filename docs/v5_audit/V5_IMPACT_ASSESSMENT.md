# RPH V5 第一阶段：改动量评估报告

> 对象：`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`（V5 第一阶段开发大纲）
> 基线：`main` @ `8aca5cc`（V4.0.1 = `3abbaec` + V5 文档提交）；工作树有 3 处主机路径适配的未提交改动
> 方法：四条线（P/C/F/T）各自只读审计 + Lead 交叉复核，明细见同目录 `P_gap.md` / `C_gap.md` / `F_gap.md` / `T_gap.md`
> 日期：2026-12-01

---

## 0　一句话结论

**V5 不是 V4 的增量补丁，而是「保留 V4 计算骨架 + 新增四个横切产物」的结构性扩展。** 需要新写约 **8.2k–12.6k 行**生产代码、修改约 **2.7k–4.2k 行**（另有 1.8k–2.9k 行测试），合计改动量与现有 `rph_core`（54,088 行）的 **20%–30%** 相当；人力约 **67–156 人日**（中枢 95–100），不含真实 QC 算力时间。

但**行数不是主要风险**。真正的风险集中在 5 个「计划未定义或未核实」的决策点上，其中任何一个选错，单项就会上下浮动 6–15 人日。详见 §6。

---

## 1　盘点结果总览

| 线 | 新写 | 修改 | 人日（乐观 / 中枢 / 悲观） | 一句话定性 |
|---|---|---|---|---|
| **P** 化学定义 / S0 | 1,440–2,130 | 640–1,070（18–22 处 / 8 文件） | 15 / 20–22 / 30 | 断链在**数据**不在代码：工作簿没有原子映射 |
| **C** S1–S4 / L1–L4 | 2,300–3,400 | 1,800–2,500（39 处 / 12 文件） | 26 / 34–40 / 66 | 骨架能复用，但「资产级义务图」完全不存在 |
| **F** 本征特征 | 2,500–3,800 | RPH 侧另 6–12 人日 | 18 / 26 / 40 | 规格已写好（V4_ML_CONTRACT），原料「代码在、管线不产」 |
| **T** 标签 / 训练 | 1,960–3,220 | ~150–300 | 8 / 13 / 20 | 仓库里几乎无可复用代码，但可以立刻独立开工 |
| **合计** | **8,200–12,550** | **约 2,700–4,200**（已扣重复） | **67 / 95–100 / 156** | 测试另计 1,800–2,900 行 |

> 去重说明：P 与 C 都改 `v4_orchestrator._load_variants`（P 表 `:1574-1599`，C 表 M01 `:1574-1600`），按 C 口径计一次，已在合计中扣减约 40–70 行。

**C 线是唯一的关键路径**（34–40 人日），其余三线可并行；但 P 的化学裁决会串行压到 T 的出数环节。

---

## 2　V5 相对 V4 的五处结构性错位

这五条决定了「为什么不能靠加配置解决」。

### 2.1　计算身份 vs 实验条件混在一起

`V4Orchestrator._condition_metadata`（`v4_orchestrator.py:1910-1932`）取 `raw_row` 的溶剂/温度/路易斯酸，并把结果塞进 `condition_signature` → `s0_signature_payload`（`:238`）→ S2 签名（`:675`）。后果有两个：

- 改一个实验条件，会连带失效昂贵的 S2 扫描；
- `charge=0`、`multiplicity=1` 在 `:1916-1917` 硬编码，**开壳层体系无法表达**。

V5 §5 明确要求条件只进实验层、计算身份只由化学内容决定。这是一次横跨 orchestrator/S0/S2 的身份模型拆分。

### 2.2　单一前体 → 多物种图

`v4_orchestrator.py:281-286` 只有一条前体分支（`canonical_precursor_smiles or mapped_precursor_smiles`）；`:993-996` 每个变体只有一个 TS 槽位 + 可选 INT；`:1578-1582` 在缺支路产物时**回退主产物**——正是 V5 §4 明令禁止的行为。

V5 要求「每个活性反应物各自建档 + 每条边可多个 TS」。这不只是循环改多层，而是「变体（variant）」这个概念要被「物种 / 义务（obligation）」取代。

### 2.3　S1 的排序分含温度项，还被用来截断

这是文档说的「避免沿用含温度布居的截断」，**实测确有其事**：

```
censo_lite.py:860-868   score = E(B97-3c) + G_rrho(xTB, T)
censo_lite.py:1438-1443 保留 (score - min) ≤ 2.5 kcal，再 [:max_keep=10] 截断
censo_lite.py:1503      selected = rank1
censo_lite.py:1533-1536 selection_basis = "complete_s1_free_energy"
```

也就是说，**298.15 K 下的布居数决定了哪些构象进入昂贵的下游**。V5 §5 要的是电子能排序、全量保留、冻结规则版本化。改动量 100–150 行，但会改变 S1 的输出语义，进而影响所有下游缓存键。

### 2.4　一个几何一套能量 → 一个几何多套能量

`FidelityProfile`（`steps/fidelity_profile.py:266+`）是约 70 个扁平字段的不可变快照，只有**一对** `sp_method` / `sp_basis`，且 `_STAGE_DEFAULTS` 按 S3/S4 两档写死。

V5 的 L2 要求「同一几何上同时保留 r²SCAN-3c 与 ωB97X-3c 能量」；L1 又是另一套（ωB97X-D4/def2-SVP + RI-revDSD-PBEP86-D4/2D）。现有结构表达不了「一几何多能量集」，必须新增一层协议/能量集概念（约 430–650 行，属中等改写而非加四个 dict）。

### 2.5　阶段级核销 → 资产级核销

- `_write_run_manifest`（`:1964-2075`）只写阶段状态与计数（`s1_complete` / `failed` 等），不是逐资产；
- S3/S4 只要 manifest 存在就写 `"status": "complete"`（`:2040-2053`），不读结构状态；
-  checkpoint 的复用粒度是 stage/scope（`v4_checkpoint.py:237-301`），签名只哈希**输入**几何（`:1079-1086, 1203-1210`）；
- `sqlite3` 在 `rph_core/` **零命中**；`obligation` 概念全仓只出现在 V5 文档里。

所以 V5 §3 的 `qc_asset.v1.json` + SQLite 队列/租约/唯一键是**完全新写**，也是 C 线单块最大的工作量（1,300–2,000 行）。

---

## 3　逐线差距要点

### 3.1　P 线：数据里没有原子映射

`load_s0_reaction_record`（`s0_record.py:66`）强制要求三样东西（`:82, :85, :92`）：`rxn_smiles_mapped`、`mapping_trusted_for_mechanistic`、**恰好两对** `mechanistic_forming_bonds`。

而 V5 的源数据（`data/v5/nitrone_3plus2_dataset_20261130.xlsx`，11 列）**没有任何映射列**；仓库内也没有映射器（`rxnmapper` / `rdChiral` / `MCES` 全部零命中）。V4 吃的是外部产出的 `data/reaxys_cleaned.csv`（40+ 列、已映射、已分机理），V5 的工作簿要跨过这整段鸿沟。

`compile_graph(..., approved_edits, ...)` 里的 `approved_edits` 由谁产出，**计划没写**——这是 P 线 15 人日与 30 人日之间的分水岭。

其他关键事实：

- `config/mechanism_templates.yaml` **没有任何代码读取**（`.py` 中零命中）；真正生效的是 `graph_builder.py:46-60` 的硬编码 `CYCLO_MODE_CONFIG`。文档说「已有四类模板」在文件层为真、契约层为假。
- `graph_builder.py` / `clean_adapter.py` / `classifier.py` 共 1,507 行**未接线且零测试**；`add_dr_pathway`（`:638-650`）会覆盖主路径边——这是没被测试抓到的缺陷。所谓「复用 graph_builder」等于启用一段没人跑过的代码。
- `_source_data`（`s0_artifact_writer.py:252-259`）把整行 105 列（含产率/dr/温度）写进 `mechanism_graph.json`，且整行 sha256 进了 checkpoint 签名。这与 §4 验收项「改变条件/标签后化学内容哈希不变」**正面冲突**。
- DR 翻面结果今天直接决定 S1/S2 真实计算的产物个数（`dr_completion.py:315` → `variant_registry.json` → `v4_orchestrator._load_variants`），不是删 22 行先验就能拆的。
- `#31` 的两个产物实测为**区域异构**（同分子式 `C27H37NO2Si`，`C–O–N` 连接次序不同），`stereo_smiles.py` 只能翻立体，帮不上。
- `#33/#34` 分子式差 `+N+H` / `+C+N+3H`，现有 loader **不查守恒**，会静默生成不守恒主边。

### 3.2　C 线：骨架可用，义务图不存在

- `plan_jobs` / `run_pending` **无任何对标物**，是纯新写。最接近的三块拼图（临时 `structures` 列表、`run_structure_queue` 线程池、`StageProgressReporter`）都缺依赖边、缺租约、缺持久化。
- L1–L4 四档全部判「中等改写」，**没有需要重写的档**：三遍 DAG、canonical 选择、结构身份、热化学合成都保留。四档合计约 1,300–1,800 行修改。
- 验收五项里：极小值 ✔、TS 虚频振型 ✔、IRC 双向 ✘（机制齐备但只在 INT 塌缩救援里触发）、S4 保留 S3 ⚠（无结构性断言）、删波函数只重算依赖 ✘（签名只哈希输入）。
- 文档写的「PEB 的 `--alpb`」**不准确**：字面 `--alpb` 只在不可达的 legacy xTB 分支（`peb_engine.py:1287,1313,1371,1758`）；现役 ORCA-GFN2 路径的溶剂来自 `defaults.yaml:644-645`。
- `peb_scanner.py` 只有 10 行，是 `peb_engine.PEBScanEngine` 的薄壳，不是独立实现。
- `superseded_archive` 是**目录级**归档，不能逐资产。
- 气相默认的改动面：`defaults.yaml` 有 **10 处** `solvent: acetone`（`:73,124,138,166,374,416,438,447,644,690`），外加 CENSO 两处隐式默认（`censo_lite.py:251`、`censo_lite_runtime.py:300`）；`orca_interface._render_route`（`:724-737`）会自动追加 `CPCM(Acetone)`，`solvent: ""` 会回落而无法关闭，只有字面 `"none"` 才行。

### 3.3　F 线：规格有了，原料没有

- **好消息**：`docs/V4_ML_CONTRACT.md`（470 行）已经逐阶段定义了字段路径、34 列基线、`FeatureSpec`、缺失语义枚举、`schema_signature` 算法，连 `rph_features` 的 8 个模块名都点好了。约 70% 的**语义**可复用。但它是**宽表**，V5 要**长表 parquet**——语义可复用、表结构须重写。
- **坏消息**：F1 的两类原料是「代码在、管线不产」。
  - `charge_reader.py` / `fchk_reader.py` / `multiwfn_runner.py` 在 V4 里**零调用者**，且只吃 Gaussian 的 `.fchk/.wfn/.wfx`——V4 只跑 ORCA。
  - `orca_input_renderer.py:69` 把 `nopop miniprint` 硬编码进**每一条**路由。实测 181/181 输入含 `nopop`、362 个输出里 **0 个**有 Mulliken/Loewdin、181 个有 `ORBITAL ENERGIES`、181 个 `.gbw` 在盘。
  - 结论：**HOMO/LUMO 零重算可得；反应中心电荷与键级必须改路由重算（或用 `.gbw → 2mkl → molden → Multiwfn`，而仓库里没有 2mkl 调用）。**
- Hirshfeld / Mayer 全库零命中——比文档说的「补解析」更重：没有骨架、没有产出源。
- `compute_ml_usability` 确实忽略 `geometry_consistent`（`ml_quality.py:21` 那行 `_ = geometry_consistent`）。但顺藤摸到 `engine.py:3206` 会发现它等于 `freq_geometry_hash == sp_geometry_hash`，而 pass3 里两者都被赋成同一个 `canonical_geometry_hash`——**结构上近乎恒真**，承担不了「几何一致性证据」。
- `read_refinement_manifest` 只有「读」没有「校验」：119 行里没有 sha256 比对、没有理论等级对账、没有端点身份核对。
- `multifidelity_pair` 在契约里是 `false (reserved)`，而 V5 的 L3/L2 桥接正需要它。

### 3.4　T 线：最干净的一条，但数据会卡住交付

- 仓库里**没有** xlsx 导入器、pandas/sklearn/pyarrow、标签状态机、分组 CV、基线、任何训练代码。`requirements.txt` 只有 numpy/scipy/rdkit/pyyaml/matplotlib/pytest/rich。
- `V4_ML_CONTRACT` 能直接继承的只有缺失语义、版本签名、命名和双温轨道；它的标签是标量、折是随机切分、`temperature_c` 还被列为 TARGET。复用约省 150–250 行（占总新写 6–10%）。
- **可立即开工**的部分（T1：导入 + 标签 + 条件 + 覆盖账 + 折 + B0/B1）约 5–9 人日，不依赖任何人。
- 数据侧 22/50 行（8/19 结构对）底物→产物分子式不守恒，必须先由 P 判定上游步骤。这**不拖慢写代码**（+1–2 人日防御性解析），但会拖慢出数字：41 个数值标签里有 18 个落在这些行上，可立即用于本征特征训练的只有约 21–23 个观测。

---

## 4　文档断言核实结果

四线共复现了文档中的关键数字，**准确性总体很高**，但有明确偏差。

### 4.1　复现成立的

| 断言 | 结果 |
|---|---|
| §2 工作簿统计（50/47/17/19/19/41、15 DOI、产率分布、dr 行） | **逐项实测一致**，SHA-256 与字节数一致 |
| §2「逐组排工」抽查五条（#2/#31 双产物、#25–28 dr、#1 两步 54%、#46 氧化、第 52 行无编号） | **全部命中** |
| §8 回归基线「55 通过 / 4 失败」 | **在该 5 文件子集内复现**；失败原因是测试用 `object.__new__` 构造 orchestrator 缺 `rerun_failed_s3` / `rescue_only`。但**整个测试套件是 10 失败 / 485 通过**（见 §4.3），文档的子集口径把问题说小了 |
| §8 CLI `python -m rph_core --csv … --stop-after s4` | **属实**（但 `--stop-after` 的 choices 不含 `s0`，`rph_core/AGENTS.md` 的写法已过时） |
| §5 对 V4 的三条假定（单一 precursor / 每变体一 TS+可选 INT / 缺支路回退主产物） | **全部成立**，行号可查 |

### 4.3　全量测试基线（新增实测）

在 `.venv`（Python 3.11）与 conda `base`（Python 3.13）下各跑一次全量，结果**完全相同**：

```text
10 failed, 485 passed, 21 skipped, 5 xfailed, 2 xpassed
```

失败分两类，与工作区未提交改动无关（在 HEAD 上即存在）：

| 类别 | 数量 | 内容 |
|---|---|---|
| **测试夹具缺陷**（文档已提的那类） | **8** | `object.__new__` 绕过 `__init__` → `AttributeError: 'V4Orchestrator' object has no attribute 'rerun_failed_s3'`。分布在 `test_s0_record_restore`、`test_v4_s1_full`、`test_v4_variant_orchestration`×3、`test_v4_p4p5_structure_identity`×2、`test_v4_p7p8_conditions_observability` |
| **测试与配置漂移**（文档未提） | **2** | `refinement.irc.max_iter` 在配置里是 **30**、`IRCJobSpec.max_iter` 默认 **5**，而测试断言 **50**（`test_fidelity_profile.py:330`、`test_qc_hessian_rendering.py:81`） |

结论：修复量很小（8 处夹具补 2 个属性 + 2 处断言对齐），**但「基线全绿」这个前提目前不成立**，V5 计划 §8 说的「先修复基线测试再开展真实 QC 冒烟」是对的。

### 4.2　不准确或有遗漏的

| # | 文档说法 | 实际 |
|---|---|---|
| 1 | 「`mechanism_templates.yaml` 已有四类模板」 | 文件层为真，**契约层为假**：无任何代码读取；实际是 `graph_builder.py:46-60` 硬编码 |
| 2 | 「PEB 的 `--alpb`」 | 现役 ORCA-GFN2 路径不带该参数；`--alpb` 只在不可达 legacy 分支 |
| 3 | 「`charge_reader.py` 现支持 NBO/CM5/Mulliken」 | 字面为真，事实为零调用者 + 只吃 Gaussian 格式；ORCA 侧全部 `nopop`，实际无电荷数据 |
| 4 | 「`read_refinement_manifest` 读取并校验」 | 只有读，无校验 |
| 5 | 「复用 `superseded_archive` 做资产级归档」 | 它是目录级，不能逐资产 |
| 6 | 「V4 已有按变体的计算和恢复」 | 计算有；恢复是**阶段整块**失效，不是按变体 |
| 7 | §4 未提 `_source_data` 的副作用 | 它把整行标签写进 `mechanism_graph.json` 并使整行哈希进签名，**违反自己的验收项** |
| 8 | §6 同时要求「QC 调用次数为 0」与「反应中心电荷和键级」 | 现状下**互斥**，需拍板 |
| 9 | §3 缓存粒度要求 SQLite 唯一键 + 单写者租约 | 仓库 `sqlite3` 零命中，从零开始 |

---

## 5　环境与基线问题（低工作量但会绊住开工）

| 问题 | 事实 | 成本 |
|---|---|---|
| **运行时环境（已定）** | 实际运行统一走 **conda**。`base`（`/home/xieningke/anaconda3`，Python 3.13.9）已有全部依赖：pandas 2.3.3、scikit-learn 1.7.2、pyarrow 21.0.0、rdkit 2026.03.2、scipy 1.16.3、openpyxl 3.1.5。实测 `conda run -n base python -c "import rph_core.v4_orchestrator"` 通过，`pytest tests/test_v4_protocol_contract.py` 3 passed | **已解决**，无需新建环境 |
| Python 版本 | 由 conda `base`（3.13.9）承担运行；系统 `python` = **3.9.25** 仍会在 `import rph_core.v4_orchestrator` 时报 `TypeError`（`step3_lowlevel/__init__.py:25` 用了 `X \| Y` 却缺 `from __future__ import annotations`），`.venv` 是 3.11.13 | **2 行**；仍建议修，避免有人误用系统 python 或 `.venv` |
| 无打包 | 无 `pyproject.toml` / `setup.py` / `setup.cfg`，`bin/rph` 仍 import 已删除的 `rph_core.orchestrator`（坏入口）；可用入口是 `bin/rph_run` 与 `python -m rph_core` | 打包 + 6 个 CLI 入口约 2–3 人日 |
| 缺数据科学依赖 | `.venv` 缺 pandas/sklearn/pyarrow；但 conda `base` 已齐（见上），`requirements.txt` 仍应补记 | **0**（走 conda）；若坚持 `.venv` 则 0.5–1.5 人日 |
| 命名冲突 | 代码里已有大量 `V5.1` 注释（`geometry_guard.py:353`、`scan_policies.py:6`、`cleaner_adapter.py:201`、`peb_engine.py:1734`、`reference_states.py:57`），指的是**旧路线图**，与本次 V5 + L1–L4 编号体系无关 | 0（但会持续误导评审与新人） |
| 无实产物对账 | 磁盘只有 `Output/_smoke_s1`（S0+S1 真实跑过）；无 S3/S4 产物，契约引用的 `RPH_Test_Results/`、`scripts/audit/` 都不存在 | 影响 F 的字段核对分辨率 |

---

## 6　拍板清单（1 项已关闭，新增 1 项）

工作量区间之所以宽（67–156 人日），主要不是估算粗糙，而是这些问题**没有答案**。

| # | 决策点 | 选 A | 选 B | 差值 |
|---|---|---|---|---|
| 1 | **`approved_edits` 谁产出？**（P 的原子映射来源） | 化学家按 YAML/CSV 给出 | P 自建映射器（或接外部 rxnmapper） | **P 15 ↔ 30 人日** |
| 2 | **义务图要不要真落 SQLite 租约？** | JSON 义务图 + 阶段级恢复（薄壳） | SQLite 队列/租约/唯一键 + 全资产依赖闭包 | **C 单项 6 人日，总量 ±1.4k 行** |
| 3 | **「电荷/键级」与「QC 调用 = 0」二选一** | 去 `nopop` 重算（181 个 SP 起） | 保留 0 重算，取消 F1 的电荷/键级特征 | **F 数人日 + 真实算力** |
| 4 | **选择性 / 池×份额两项是否按「不可估计」交付？** | M0 即冻结为 `not_estimable` | 坚持出数字（需要补数据） | **T 少 2–4 人日，但交付缩水** |
| ~~5~~ | ~~ORCA 6.1.1 是否支持 L1/L3 的方法~~ | **已核实：全部支持** | 见 [`ORCA_METHOD_PROBE.md`](ORCA_METHOD_PROBE.md) | **已关闭**；但 ωB97X-3c 须裸写、revDSD-PBEP86-D4/2021 须显式 AuxC |
| **6（新）** | **L3 的 TS 频率走数值还是解析？** | A：ORCA `XTB2 OptTS NumFreq`（单引擎，40 原子 132 s/驻点） | B：ORCA OptTS → 外部 `xtb --hess`（40 原子 2.9 s，跨引擎交接） | **C 线 30–60 行接线 + 一个一致性校验**；A 则是全表 CPU 时间大幅上升 |

> **第 5 条已于 2026-12-01 实跑核实并关闭**（水分子最小输入，非真实体系）。四档协议的关键字全部可用：`r2SCAN-3c`、`wB97X-3c`、`wB97X-D4`、`revDSD-PBEP86-D4/2021`、`XTB2 NumFreq`、`XTB2 OptTS NumFreq`。
> 由此 **原先第 5 项关闭**，C 线「L1/L3 可能白写」的风险撤掉；但探测又暴露出一个新的协议选择（第 6 项：XTB 频率数值 vs 解析），所以待拍板项仍是 5 个。LOC 估算不变——那 250–350 行仍要写。详见探测报告。

---

## 7　建议的推进顺序

### 7.1　MVP 切法（约 67 人日）

只做 **L4 + L2 + 首批真算**，义务图先用 JSON、不上 SQLite、不上 L3/L1：

| 里程碑 | 内容 | 依赖 |
|---|---|---|
| M0 | 冻结四份交换样例（`reaction_graph.v1` / `qc_asset.v1` / 特征长表 / 观测台账），四方共用同一 IDs 与单位 | 无 |
| M0.5 | 环境收口：**统一走 conda `base`**（依赖已齐）、修 3.9 导入、修 8 处测试夹具 + 2 处断言漂移、打包与 CLI 骨架 | 无 |
| T1 | 导入器 + 标签状态机 + 覆盖账 + 折 + B0/B1（**可立即开工**） | 无 |
| P1 | 新图模型 + `compile_graph` + 校验器 + writer | 决策点 1 |
| C1 | L4（S1 改写：气相、r²SCAN-3c、冻结保留规则） | ~~决策点 5~~ 已核实 |
| C2 | L2（S3/S4 改写：一几何多 SP、强制双向 IRC、按边多 TS）+ 义务图薄壳 | 决策点 2 |
| F1 | `rph_features` 长表 + HOMO/LUMO + 构象/路径特征 | C 的 manifest |
| T2 | B2/B3 + OOF | P/C/F 的产物 |

### 7.2　风险前置项

1. ~~先跑方法可行性~~ **已完成**：四档协议关键字全部可用（[`ORCA_METHOD_PROBE.md`](ORCA_METHOD_PROBE.md)）；但仍需用真实体系实测 OptTS 收敛率与大体系成本。
2. **先把 `approved_edits` 的来源定死**（决策点 1），否则 P 的估算是二倍的。
3. **P 的化学裁决要早启动**：11 组 44 行（88%）需要人工指认，串行压 4–8 人日到 T 的出数上。
4. **M0 就冻结 `not_estimable` 分支**（决策点 4），别等 M3 才发现选择性和池分解出不了数字。
5. **去重 P/C 对 `_load_variants` 与 `_condition_metadata` 的改动**，否则会两次改动同一处身份逻辑。

---

## 8　置信度与未核实项

| 判断 | 置信度 | 依据 |
|---|---|---|
| 现状描述（四线共约 60 项核实结论） | **高** | 逐行读源码，每项带 `文件:行号` |
| LOC 区间 8.2k–12.6k | **中**（±40%） | 按模块拆分估算，未做原型 |
| 人日 67–156（中枢 95–100） | **中低**（±50%） | 方差主要来自 §6 的五个待决项 |
| 数据侧统计 | **高** | 逐格实测 |

**未核实（需真实 QC 或人工裁定）：**

1. ~~ORCA 6.1.1 对 `GFN2-xTB + NumFreq`、`ωB97X-3c`、`RI-revDSD-PBEP86-D4/2021` 的可用性与关键字写法~~ **已核实**（[`ORCA_METHOD_PROBE.md`](ORCA_METHOD_PROBE.md)）：关键字全部可用。**新发现**：ORCA 的 XTB2 频率恒为数值 Hessian（`Freq`/`ANFreq` 也一样），40 原子 132 s；外部 `xtb --hess` 是解析的，同结构 2.9 s，虚频判定一致。→ 变成决策点 5（见 §6）。
2. OptTS 在真实 TS 猜测下的**收敛率**仍未测（关键字合法不等于收敛）。
2. 19 组结构的化学正确性（区域/立体归属、原位物种是否成立）——只做了分子式守恒与 SMILES 级比对。
3. `#31` 两产物是否为严格区域异构（按连接次序 + 同分子式推断，未做图同构判定）。
4. dr 的 `12:88` 是 major:minor 还是 minor:major；`>20:1` 哪一侧为上界；#25–28 的两份立体产物分别在 A 还是 B。
5. #2 的 41%/28%、#31 的 39%/51% 是否同一分母、是否经分离纯化；`54%（2 steps）` 的「两步」具体所指。
6. 真实 QC 算力与全表耗时——本次未执行任何真实 ORCA/CREST 作业，成本须先做单边基准实测。

---

## 9　给排程的一句话

运行时统一走 **conda `base`**（Python 3.13.9，pandas/sklearn/pyarrow/rdkit 全齐，实测可导入、可跑测试），不需要新建环境。如果四条线各配一人、按 MVP 切法推进，**日历时间约 7–9 周**（C 线是关键路径）；若只有一人顺序做，**约 20 周**。真实 QC 算力时间另计，且必须先用代表体系实测单边成本，再估全批——文档 §5 和 §8 也都这么要求了。

---

## 附　分线明细

| 文件 | 行数 | 内容 |
|---|---|---|
| [`P_gap.md`](P_gap.md) | 281 | 化学定义/S0：复用 16 项、修改 18–22 处、新增 7 模块 |
| [`C_gap.md`](C_gap.md) | 317 | S1–S4/L1–L4：复用 16 项、修改 39 处/12 文件、L1–L4 四档矩阵 |
| [`F_gap.md`](F_gap.md) | 453 | 本征特征：契约对照、F1 原料实测、RPH 侧三项补丁 |
| [`T_gap.md`](T_gap.md) | 421 | 标签/训练：数据审计、数据坑、T1–T3 里程碑 |
| [`ORCA_METHOD_PROBE.md`](ORCA_METHOD_PROBE.md) | — | ORCA 6.1.1 四档协议方法支持实测（L1/L3 风险已关闭） |
