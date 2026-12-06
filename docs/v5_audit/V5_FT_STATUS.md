# V5 Stage-1 F/T 现状审计：`rph_features` / `rph_ml` 是真实现还是壳

> **性质**：只读代码审计。未修改任何源码，未启动任何 QC 作业，未 `git commit`；本次唯一写入物即本文件。
> **基线**：`aae6cac feat(v5): implement stage-1 P/C/F/T pipeline with M0 integration`（79 files / +24,605）。
> 工作树另有 6 行未提交改动（`rph_core/v5/contracts.py` 在 `ensure_relative_path` 内加的 Windows 盘符守卫，约 `:510`），下文 `contracts.py` 行号以**工作树**为准；该改动不影响本报告引用的列定义段（`:212-312`）。
> **方法**：逐文件读源码 + `grep` 交叉核对 + 只读解析盘上真实 ORCA 产物 + 在内存里对真实工作簿复跑 T（不落盘）+ `pytest`。
> **关联**：契约/P/C 的状态见 `docs/v5_audit/V5_CORE_STATUS.md`；旧结论见 `docs/v5_audit/F_gap.md`、`T_gap.md`（均早于本提交）。

---

## 0. 结论摘要（先看五条）

1. **F/T 已经不是"从零写"。** `rph_features` 生产代码 5,166 行、`rph_ml` 4,502 行、两份测试 2,586 行；我实跑 `tests/test_v5_features.py tests/test_v5_ml.py` 得到 **60 passed（0 skip / 0 xfail）**。
2. **T 已经能在真实工作簿上跑出数字**：我在内存里用同源工作簿（`.v5_local/dataset/nitrone_3plus2_dataset_20261130.xlsx`，SHA-256 `ec6ae00a…b40eaf`，与计划一致）复跑导入 + `fit_core`：50 观测 / 41 可训练 / 5 折，**B0 MAE 18.11 pp、B1 21.37 pp**（B2/B3 因 F 未接入而为空）。标签机同时逐项复现计划 §2 的 50 行 / 47 编号 / 17 底物串 / 19 组分 / 19 结构对 / 41 数值产率。
3. **F 是"真解析器 + 假输入"**：解析、换算、校验层都是真实现，但它只认 M0 的 `qc_asset.v1.json`，**不读** V4 的 S1/S3/S4 `manifest.json`；而 M0 资产里的能量、HOMO、电荷、键级、频率全部由 Agent C 的 dry-run 用 `job_key` 合成（`rph_core/v5/planning/assets.py:288-318,341-343`），且资产本身**不带 synthetic/dry_run 标记**。
4. **电荷/键级在真实数据上目前一个真值都没有**：181/181 条 ORCA 输入含 `nopop`（`rph_core/utils/orca_input_renderer.py:69`），0/362 个 `.out` 有 Mulliken/Loewdin/Hirshfeld/Mayer 段；F 的电荷解析器是 Gaussian fchk / NBO 形状，**没有** ORCA Mulliken/Loewdin 解析器。M0 里 F1 的 13/13 `ok` 全是合成值，下游无法分辨。
5. **F→T 的身份桥不存在**：F 的 `entity_id` 是 graph 的 `sp_*`，T 的 `substrate_id` 是 `sub_<SMILES hash>`，`observations.pathway_id` 恒为 `None`（`rph_ml/observations.py:190`）；M0 demo 与集成测试都靠手工注入 `pathway_id`。因此真实数据上 **B2/B3 还跑不出数字**。

---

## 1. 组件 × 状态总表

状态口径：
**真实现** = 逻辑完整、有数值断言、能在（未来接入的）真实输入上产生数值；
**部分** = 有真代码，但关键路径未打通、只对合成输入成立、或覆盖不到主要模态；
**壳** = 接口/占位，不产生实质结果。

### 1.1 `rph_features`（5,166 行）

| # | 组件 | 状态 | 证据（文件:行） | 缺什么 |
|---|---|---|---|---|
| F-a | 输入读取 / 路径解析 | **部分** | 只归一化 `qc_asset.v1.json`：`sources.py:90-174`；文件指针按 `work_dir` 解析：`sources.py:338-347`；`work_dir` 缺省 `Path.cwd()`：`sources.py:101`；CLI 传 `assets` 的父目录：`cli.py:101-106` | 不读 S1/S2/S3/S4 `manifest.json`（全仓 0 命中）；不读 `run_manifest.v1.json`；`extract_features` API 本身校验 graph 仅查三个键，不调 `validate_reaction_graph`（`extract.py:407-413`） |
| F-b | ORCA / Gaussian 解析 | **部分** | ORCA `ORBITAL ENERGIES` 解析器 `charge.py:342-380`；fchk 轨道/电荷 `charge.py:206-233`；NBO NPA + Wiberg `charge.py:241-327`；Hirshfeld/Mayer 电荷 `charge.py:383-413`；Mayer 键级 `charge.py:442-478` | **无 `.gbw` 解析**（需 `orca_2mkl → molden → Multiwfn`，RPH 侧无 2mkl 调用）；**无 `.property.txt` 解析**；**无 ORCA Mulliken/Loewdin 解析器**；Hirshfeld/Mayer 解析器未在真实 ORCA 输出上核实（盘上没有含该段的输出） |
| F-c | F1 电子结构 | **部分** | `extract.py:142-286` + `charge.py`；HOMO/LUMO 优先级 evidence→fchk→ORCA `.out`（`charge.py:512-536`）；电荷先查 evidence，再按 `charge_priority`（默认 NBO→CM5→MULLIKEN→Hirshfeld→Mayer）逐模型找文件（`charge.py:539-587`）；键级 evidence→NBO_Wiberg→Mayer（`charge.py:590-622`） | HOMO/LUMO 真值可得（我用真实 ORCA 6.1.1 输出验证通过）；**电荷/键级在现有 V4 产物上只能 missing**；M0 下为合成值；`energy_unit_is_hartree`（`sources.py:1091-1096`）**定义了却无人调用**，单位未强制 |
| F-d | F2 构象系综 | **部分** | `conformal.py:251-308` 收集、`:325-427` 计算、`:130-167` 几何规则、`:182-215` 反应中心夹角；10 个特征在 `specs.py:141-155` | 代码完整、单测有数值断言；但 M0 L2 profile 不产 `conformer_search` 作业（`planning/profiles.py:81-84` 只在 L4 有），端到端 **0 个 `ok`**；从未接过真实 L4/CENSO 产物 |
| F-e | F3 路径 | **真实现（有 2 个可复现缺陷）** | `paths.py:615-910` 主流程；`:523-612` 势垒；`:240-324` manifest 校验；`:327-393` gate；`:447-467` TS 距离 | 缺陷 1：`sources.step_forming_pairs` 把 `a_xyz_idx: None` 当有效值（`sources.py:546-548`），M0 graph 的 `a_xyz_idx` 全为 `None` → 成键对恒空 → 4/4 步的 3 个 TS 距离特征恒 `missing`；缺陷 2：`m0_demo.py:141` 未传 `work_dir` → manifest 全部 `unavailable`（传对后 4/4 `valid`） |
| F-f | F4 竞争 | **真实现** | `pairs.py:392-440` 配对；`:118-203` 差值；`:238-259` 化学身份比较；`:63-102` 路径级求和 | 只有 2 个特征（`specs.py:172-185`），依赖 F3 势垒；"同实验/同底物"只做"不矛盾"检查（`pairs.py:355-363`），不做强约束 |
| F-g | 三张 parquet 与列契约 | **真实现** | 列定义 `contracts.py:212-264`；写入按契约排序 `io.py:42-49,129-142`；抽取后逐列断言 `extract.py:602-622`；测试逐列比对 `test_v5_features.py:982-984` | — |
| F-h | 缺失值语义 | **真实现** | `FeatureValue.status` 派生 `specs.py:336-381`；`missing(reason)` `:383-407`；38 个原因码 `specs.py:70-109`；行级校验 `extract.py:611-618` | 未知 reason 码会被原样放行（`specs.py:396-399`）；`method` / `charge_model` 存在 `FeatureValue`（`specs.py:344-345`）但**不写进表**（`extract.py:70-86` 无对应列），per-value 方法溯源丢失；无 V4 的 `nan_policy` 概念 |

### 1.2 `rph_ml`（4,502 行）

| # | 组件 | 状态 | 证据（文件:行） | 缺什么 |
|---|---|---|---|---|
| T-a | 工作簿导入 | **真实现** | `workbook.py:259-352`（openpyxl、合并区展开 `:182-239`、表头守卫 `:242-256`、无编号行不继承 `observations.py:126-139`）；`api.py:82-146` | 不接收也不校验工作簿 SHA；真实工作簿只在 `.v5_local/`（不入库），**没有任何代码路径引用它**；我已在内存里对真实表复跑通过（见 §6.2） |
| T-b | 标签状态机 | **真实现** | 产率 `labels.py:276-335` / 文本分支 `:145-273`；`<10%` 上界 `:210-218`；`>x` 下界 `:219-227`；`n.r.` `:149-158`；`n.d.` `:159-168`；空值 `:290-299`；两步 `:190-199`；混合物 `:176-185,200-209`；dr `:354-389`；温度/时间/浓度 `:408-499` | 数值 0-1 与 0-100 靠取值范围区分（`:311-313`），`1.0` 这类边界会成 100%；区间产率取中点（`:237-249`）是有损近似 |
| T-c | observations 台账 | **真实现** | `observations.py:151-214` 建行、`:217-231` 建表、`:239-271` 校验；列 = `contracts.py:267-300` | `reaction_id` / `pathway_id` 硬编码 `None`（`observations.py:189-190`），**没有任何赋值路径**；这意味着真实导入后路径/成对特征无法 join |
| T-d | 分组折 / 内折 / 防泄漏 | **真实现** | `folds.py:57-88` 确定性贪心、`:91-118` 外层冻结、`:121-142` 训练折内内折、`:145-165` 泄漏断言（同组不跨折） | 分组键是"整条底物组合"（`observations.py:167`），未实现计划要求的"共享核心骨架"敏感性分组；无留文献/留骨架敏感性分析 |
| T-e | B0 / B1 | **真实现** | B0 = 训练折均值 `baselines.py:161-162`；B1 = 条件 Ridge `:164-167`；预处理仅训练折拟合 `:55-64` | B1 的条件矩阵来自观测台账兜底（`features.py:203-235`），真实数据可跑（我实测有数） |
| T-f | B2 / B3 | **部分（代码真、接不上 F）** | B2 `baselines.py:169-176`；B3 内层 OOF 残差 `:178-209`；缺失时降级并写明原因 `:139-145` | 真实数据下 F 表与观测身份无法 join（见 F→T 行），B2/B3 只能输出空预测；代码本身有单测数值断言 |
| T-g | 选择性 `ln(A/B)` / 单侧约束 | **部分** | 映射 `selectivity.py:84-113`（`1:1→0`、`12:88→ln(12/88)`、反转换边）；单侧判定 `:183-203`；LOO 均值 `:206-211`；可选 F4 Ridge `:259-290` | 真实表只有 2 个点标签，`len(point)>=2` 即报 `status="ok"`（`:256-257`），实际是 2 点 LOO 均值（MAE=1.99，无统计意义）；未做分组 CV；F4 模型要求 ≥3 点（`:266`）所以永不触发 |
| T-h | coverage.v1.json 两张对账 | **部分** | 来源覆盖 `coverage.py:187-188,214-226`；机理完成 `:106-151`；训练覆盖 `:189-213` | "来源覆盖"分子=登记行数、分母=总行数，而每行必被登记 → **结构上恒 100%**；"机理完成"只数"approved 且有 steps 的 pathway"，`evidence_available` **硬编码 False**（`coverage.py:149`）；默认导入路径传 `graph=None`（`api.py:111-117`）→ `not_available` |
| T-i | evaluation / ablation | **真实现** | `api.py:238-387`；`ablation.py:26-123`；指标 `metrics.py:34-150`；OOF 契约 `oof.py:20-45` | M0 demo 不调用 `evaluate`（`m0_demo.py` 只到 fit/coverage），端到端未验证；ablation 只跑 B2/B3（`api.py:330-339`） |
| T-j | 版本 / 签名强制 | **壳（缺失）** | 全仓 `rph_ml` 无 `schema_signature` / `nan_policy` / `FeatureSpec` / `feature_version` 断言（grep 0 命中） | V4 契约 §4.3 要求训练前拒绝签名不匹配的数据集；V5 T 接受任何带 `entity_id/feature_id/value` 的 parquet |
| T-k | F→T 特征拼接 | **壳（身份桥缺失）** | `features.py:238-268` 只按 `substrate_id/product_id/pathway_id/condition_id/observation_id` 匹配 `entity_id`；`observations.py:190` pathway 恒 `None` | 没有 `species_id → substrate_id`、`graph pathway_id → observation` 的映射表或规则；M0 靠 `m0_demo.py:163` 与 `test_v5_m0_integration.py:123-124` 手工注入 `pathway_id`，并 `product_id=None`（`:124`）才让 F4 两列 join 上 |

---

## 2. 逐项核对（对应任务清单）

### 2.1 读取层：读什么、怎么解析、有没有碰 ORCA 原始输出

**输入**：`extract_features(graph, asset_index, feature_specs=None, *, work_dir=None)`（`extract.py:416-422`）。
`asset_index` 只接受 `qc_asset.v1.json` 及其派生形态：`{"assets":[...]}`、`{asset_id: asset}`、asset 序列或 JSON 路径（`sources.py:90-126`）；CLI 在含 `assets` 时按 `validate_qc_asset` 校验（`cli.py:93-98`）。`profile_id` 取 payload 或资产众数（`sources.py:135-152`）。

**路径解析**：`resolve_path` 对相对路径拼 `work_dir`、绝对路径原样返回（`sources.py:338-347`）；`asset_geometry` 只查"资产显式声明"的 xyz，不扫目录（`sources.py:477-499`）。`work_dir` 缺省为 `Path.cwd()`（`sources.py:101`）——这是一个安静的脚坑：M0 demo 直接调 API 不传 `work_dir`（`scripts/v5/m0_demo.py:141`），于是所有相对文件指针都落到仓库根，manifest 全部 `unavailable`（§6.1）。

**是否读 V4 manifest**：**否**。`grep` 全仓 `rph_features`/`rph_ml` 对 `S1_ConfSearch`、`S3_LowLevel`、`S4_HighLevel`、`manifest.json`、`censo`、`b973c` 的引用为 **0**。唯一读到的 manifest 是"资产显式声明的 refinement manifest"，经 `read_refinement_manifest` 读取（`paths.py:34,348-360`），支持 `refinement_manifest_v1` 与 legacy S3/S4 schema（`rph_core/steps/refinement/manifest_io.py:52-80`）——但触发条件是资产 evidence/files/hint 里有指针（`sources.py:983-1047`），不是去 S3/S4 目录找。

**是否解析 ORCA 输出**：解析，但只覆盖一部分。实测盘上 362 个 `.out`（181 个 ORCA 6.1.1 + 181 个 xTB `g98.out`）：

| 解析器 | 代码位置 | 真实产物验证 | 说明 |
|---|---|---|---|
| ORCA `ORBITAL ENERGIES` | `charge.py:342-380` | ✅ 181/181 可解析；样例 HOMO=-0.180678、LUMO=-0.028569 hartree | 真值可得，零重算 |
| ORCA NBO / Wiberg | `charge.py:241-327` | ⚠️ 未核实（V4 不产 NBO；只有 22 行合成片段 `tests/v5_fixtures/features/nbo_snippet.nbo`） | 正则解析，格式与真实 NBO 输出的兼容性未验证 |
| fchk 轨道 / Mulliken / CM5 | `charge.py:206-233` | ⚠️ 未核实（V4 不产 fchk；只有 11 行合成片段） | 复用 `FCHKReader`/`ChargeReader`（这两个模块在 V4 里也零调用者） |
| Hirshfeld / Mayer 电荷表 | `charge.py:383-413` | ❌ 0/362 个 `.out` 含该段 | 且表头匹配要求同一行同时出现 `hirshfeld`+`charge`，ORCA 的 `HIRSHFELD ANALYSIS` 段大概率匹配不上（未核实） |
| Mayer 键级 | `charge.py:442-478` | ❌ 同上 | 期望 `i j order` 两整数列；ORCA 的 `B( 0-C , 1-C )` 格式大概率不匹配（未核实） |
| `.property.txt` | 无解析器 | 181 个文件存在，只含总能/偶极/几何；实测 `property.txt` 仅 `&Charge` 总电荷，**无原子电荷** | — |
| `.gbw` | 无解析器 | 181 个文件存在 | 需 `orca_2mkl`，仓库无调用 |

### 2.2 F1–F4 的模块/函数清单

| 族 | 模块 | 入口函数 | 行数 | 读什么 | 产出特征 |
|---|---|---|---|---|---|
| F1 | `rph_features/extract.py` + `charge.py` | `_f1_features`（`extract.py:142-286`） | 625+679 | 资产 evidence → fchk/NBO/ORCA `.out` | `F1.homo_hartree`、`lumo_hartree`、`homo_lumo_gap_hartree`、`center_charge_e`、`center_bond_order`（`specs.py:136-140`） |
| F2 | `rph_features/conformal.py` | `compute_conformer_features`（`:325-427`）、`collect_conformers`（`:251-308`） | 437 | `conformer_search` 资产的 energy + evidence 距离/角，或 xyz | 10 个：n_valid / n_geometry_valid / n_hit / hit_ratio / span / mean / preorganization / d_min / d_mean / angle_mean（`specs.py:141-155`） |
| F3 | `rph_features/paths.py` | `compute_step_features`（`:615-910`） | 968 | 图 step + step 级 TS 资产（`species_id=null, step_id, role=ts`）+ 频率/IRC 证据 + refinement manifest | 9 个：ΔE‡、反应能、d1、d2、异步性、虚频数、模式有效、IRC 端点、步序（`specs.py:160-168`） |
| F4 | `rph_features/pairs.py` | `compute_pair_features`（`:118-203`）、`competition_pairs`（`:392-440`） | 450 | 主/竞争 pathway 的净反应物化学身份 + F3 逐步聚合 | 2 个：ΔΔE‡、ΔΔE_rxn（`specs.py:172-185`） |

F3 的 TS 解析有明确的两级回退：图内 TS 物种 → step 级 TS 资产（`paths.py:86-111,662-740`），并要求 TS 与反应物共享 method/level/reference（`paths.py:523-612`）。这是真实的、有数值断言的实现，不是占位。

### 2.3 三张 parquet 的列定义与契约一致性

- 列定义**唯一来源**：`rph_core/v5/contracts.py:212-264`（`SPECIES_FEATURE_COLUMNS` / `PATH_FEATURE_COLUMNS` / `PAIR_FEATURE_COLUMNS` / `FEATURE_TABLE_COLUMNS`）。
- 特征目录（family/id/unit/description）在 `rph_features/specs.py:135-191`，与列契约是两层东西；F 只把目录里的 `feature_id` 填进契约列。
- 写入路径按契约列顺序重排（`io.py:42-49`），抽完立刻断言（`extract.py:602-622`：缺列、status 空、missing 带值、ok 无值、ok 非数值都会抛 `ContractError`）。
- 测试逐列比较 `list(frame.columns) == list(contracts.*)`（`test_v5_features.py:982-984`）。
- **结论：一致，且是强制一致（不是约定）。**

### 2.4 缺失值语义

- 行级三态：`status ∈ {"ok","missing"}`；`missing` 必须 `value is None` 且 `reason` 非空（`specs.py:348-350` + `extract.py:611-615`）。
- 原因码是 38 项闭集（`specs.py:70-109`），覆盖无资产/资产不可用/无能量/无构象/几何不可用/无 HOMO-LUMO/无电荷输出/无键级输出/自旋不匹配/参考不匹配/manifest 各类失败/无竞争路径等。
- 与 V4 的关键差别：**没有** `DEGRADED_FALLBACK` 的对应物。F 在多个资产里按 `level_priority` 选一个（`sources.py:707-718`）并把它当 `ok` 写出，只在 `level` 列留下等级；如果实际是低保真兜底，表里看不出"降级"。
- `FeatureValue` 里的 `method` / `charge_model` / `extra`（`specs.py:344-346`）不会落进 parquet（`extract.py:72-85` 只写契约列），所以"这个电荷来自 NBO 还是 CM5"在成品表里**不可查**——与计划 §6"对每个值保留来源、公式版本、单位与质量标志"相比，只保住了来源资产、等级、单位和状态。

---

## 3. 与 `V4_ML_CONTRACT` 的对照

参照 `docs/V4_ML_CONTRACT.md`（470 行）。总判断：**V5 继承了语义意图（单位进名字、缺失要带原因、训练折内预处理、防泄漏分折、选择性单侧约束），但几乎没继承列空间和机制。**

### 3.1 34 列基线：语义映射约 10/34（7 个特征列 + 3–4 个元数据/标签列），原名继承 0/34

| V4 契约块（`V4_ML_CONTRACT.md:54-63`） | V5 对应 | 状态 |
|---|---|---|
| META 7 列（`reaction_id`、`branch_id`、`condition_id`、`temperature_c`、`yield_fraction`、`dr_major`、`dr_minor`） | `observations` 有 `condition_id`、`temperature_c`、`value`(百分数)、`dr_value`(单一比值) | **部分**：`reaction_id`/`pathway_id` 存在但恒 `None`；`yield_fraction` 改为 percent points；`dr_major/dr_minor` 合并为一条 `dr_value` |
| `thermo.*` 8 列 | 仅 `F3.delta_e_barrier_kcal`、`F3.reaction_energy_kcal` 近似 `dE_ts_int`/`dE_rxn_total` | **2/8**：无 Gibbs、无 `dE_ts_product`、无 `dE_int_product`、无 `dE_major_minor`、无 `dE_act_total`、无 `energy_source` |
| `geom.*` 5 列 | `F3.ts_forming_distance_1/2`、`F3.ts_asynchronicity` | **3/5**：`asynch_index`、`rg_ts` 丢弃 |
| `freq.*` 3 列 | `F3.ts_n_imaginary_frequencies`（只给计数） | **1/3**：`imag_freq_cm1` 数值、`zpe_hartree` 丢弃 |
| `ts.*` 3 列 | `F3.ts_mode_valid`（二值） | **1/3 且有损**：`stationary_class` 被压成 0/1，`mode_identity`、`alignment_score` 丢弃 |
| `int.*` 4 列 | 无 | **0/4**：整个中间体维度未实现 |
| `qc.*` 4 列 | 无显式列（只有行 `status`） | **0/4**：无 `has_gibbs`、`forming_bonds_valid`、`energy_source_sp`、`energy_ground_truth` |

C1–C8 扩展（契约 +61–71 列，合计 95–105 列）→ V5 全部特征合计 **26 个**（F1 5 + F2 10 + F3 9 + F4 2），约为契约上限的 25%。丢失的重点：
- C1 的 Boltzmann 布居、`relative_free_energy_kcal`、`ensemble_thermodynamics.*`（F2 只取相对电子能，不做布居加权）；
- C2 的热化学分解（dG/dH/TdS/dZPE）；
- C4 的振动描述符（S_vib/Cv）；
- C5 的 TS 模式几何（Hessian 对角化、alignment）；
- C6 的中间体描述符（well depth、above product、RMSD to TS）；
- C8 的 Mulliken/Loewdin/Fukui/QTAIM 等电子结构（F1 只做 HOMO/LUMO/gap/中心电荷/中心键级）。

### 3.2 `FeatureSpec`：10 个字段只剩 4 个

V4：`column / cluster / unit / physical_meaning / formula / source / missing_reason / nan_policy / layer / backend`（`V4_ML_CONTRACT.md:106-119`）。
V5：`family / feature_id / unit / description`（`specs.py:125-131`）。
丢弃：`physical_meaning`（有 description 近似）、`formula`、`source`、每列 `missing_reason`（改为行级 reason）、`nan_policy`、`layer`、`backend`。
同时 V4 的 `ManifestExtractor.declare_features()` + `run()` 强制"声明列 = 产出列"机制（`V4_ML_CONTRACT.md:121-135`）没有对应物；V5 的强制点是"行数与列名契约"，不校验特征目录与产出的关系。

### 3.3 缺失枚举：4 → 38 + `status`，但降级语义丢了

| V4 枚举 | V5 近似 | 说明 |
|---|---|---|
| `MISSING_ARTIFACT` | `no_asset`、`missing_energy`、`missing_*_output`、`geometry_unavailable` | 粒度更细 |
| `MISSING_MANIFEST_ENTRY` | `manifest_unavailable`、`manifest_unreadable`、`manifest_schema_invalid`、`manifest_ts_structure_missing` | 更细 |
| `DEGRADED_FALLBACK` | **无** | F 用等级优先选资产，降级不标记；这是语义缺口 |
| `NA_STRUCTURE` | `no_reaction_center_definition`、`no_second_forming_bond`、`no_competition_path` | 按场景拆开 |

`nan_policy ∈ {keep, drop, zero_fill}`（`V4_ML_CONTRACT.md:151-152`）**完全未实现**；V5 的缺失处理是训练折内 `SimpleImputer(median)`（`baselines.py:55-64`），不是注册表驱动的执行语义。

### 3.4 版本契约：从"内容签名 + 训练硬拒绝"退化为"字符串标签"

- V4：单一 `SCHEMA_VERSION` + `get_schema_signature()`（SHA-1 覆盖 specs/columns/plugins）+ 训练前断言不一致即硬停（`V4_ML_CONTRACT.md:172-203`）。
- V5：只有 `feature_version="f1.1.0"` / `spec_version="specs.f1.1.0"`（`specs.py:30-33`）和 `features.v1.json.schema_version`；**没有** `schema_signature` 算法，**T 侧也不读/不校验** `feature_version`。
- 后果：F 的 26 列定义改了阈值或单位，T 会静默接受旧表，只要列名还在。

### 3.5 阶段 manifest 契约（§5）：只保留"refinement manifest 可被引用校验"

V4 契约规定的 S0 `forming_bonds`、S1 `candidates[].b973c_sp_energy_hartree` / `boltzmann_population` / `ensemble_thermodynamics`、S3 `structures[].sp_energy_hartree` / `thermochemistry.*` / `canonical_frequencies_cm1` / `ts_classification.*` / `int_classification.*`、S4 高保真优先——**V5 F 一个都不读**。F 只认 C 重新打包的 `qc_asset.v1.json`；唯一例外是 F3 的 refinement manifest 校验（读的是 C 侧生成的 `refinement_manifest_v1` sidecar，或资产显式指向的 V4 S3/S4 manifest，但后者要求 `geometry_hash`，V4 legacy 常缺 → 直接 `geometry_hash_missing`，`rph_features/README.md:99-102` 已自认）。

---

## 4. 电荷/键级特征的真实来源

### 4.1 事实链

1. **生成端把电荷打印关掉了**：`orca_input_renderer.py:69` 在**每一条**路由后追加 `noautostart miniprint nopop`；`orca_interface.py:2284` 的 NEB 路由同样带 `nopop`。
2. **实测确认**：`Output/_smoke_s1` 下 181 个 `.inp` **181/181** 含 `nopop`；362 个 `.out` 中 **181** 个是 ORCA、**181/181** 有 `ORBITAL ENERGIES`；含 `MULLIKEN ATOMIC` / `LOEWDIN ATOMIC` / `Hirshfeld` / `Mayer` population 段的 **0 个**；181 个 `.gbw` 与 181 个 `.property.txt` 在盘。
3. **`.property.txt` 不含原子电荷**：我打开 `conf_0001_2b3478c5.property.txt`，只有 `$Calculation_Status`、`$Geometry`、总 `&Charge` 等；`grep -i charge` 仅总电荷一行。
4. **F 的解析器形状不对**：Mulliken/CM5 只从 **Gaussian fchk** 读（`charge.py:218-233` → `ChargeReader`）；NBO 从文本读（`charge.py:241-327`）；**没有** ORCA `MULLIKEN ATOMIC CHARGES` / `LOEWDIN ATOMIC CHARGES` 解析器。因此即使 M1 把 `Print[P_Mulliken]` 打开，F 也不会解析——还必须补解析器。
5. **HOMO/LUMO 是唯一现在就能拿真值的**：`read_orca_orbital_energies` 在真实 ORCA 6.1.1 输出上返回 `(-0.180678, -0.028569)`；但前提是资产声明了该 `.out` 文件，而 M0 dry-run 不写 `.out`。

### 4.2 三条路径的判定

| 场景 | HOMO/LUMO | 中心电荷 | 中心键级 | 依据 |
|---|---|---|---|---|
| **真实 M1（沿用 `nopop`）** | ✅ 真值（若声明 `.out`） | ❌ `missing_charge_output`（`extract.py:236-238`） | ❌ `missing_bond_order_output`（`extract.py:273-277`） | 无任何电荷段；F 不伪造 |
| **真实 M1（改打印选项）** | ✅ | ⚠️ 取决于先补 ORCA 格式解析器；当前只有 Gaussian/NBO 形状 | ⚠️ 同上（ORCA Mayer 表格式未适配） | `charge.py:539-622` |
| **M0 dry-run（当前仓库默认）** | ⚠️ **合成值**（`assets.py:307-318`） | ⚠️ **合成值**（`assets.py:288-293,341-343`，`charge_model="mulliken"`） | ⚠️ **合成值**（`assets.py:296-304,343`） | F 把 evidence 当一等公民（`charge.py:549-555`），照单全收 |

### 4.3 关键风险：合成值不可辨识

- `qc_asset.v1.json` 的资产条目**没有** `synthetic` / `dry_run` / `provenance` 标记（字段清单 `rph_core/v5/planning/assets.py:515-545`）；只有 `run_manifest.v1.json` 有 `"dry_run": true`（`runner.py:501-502`），而 F 不读 `run_manifest`。
- F 写出的 `features.v1.json.provenance` 也不带执行器信息（`extract.py:358-399`：reference method/level、profile、run_id、source_assets、f3_evidence… 没有 `dry_run`）。
- 实测 M0：`F1.center_charge_e` 等 13/13 `ok`，数值如 `sp_r1_nitrone` 电荷 `+0.354903`、键级 `0.855`、HOMO `-0.3101`——量级与真实值无法肉眼区分。**当前仓库里"跑出来的 F1 电荷/键级"就是哈希合成值。**

### 4.4 结论

> 在 `nopop` 不除、且不补 ORCA 解析器的情况下，**电荷/键级特征没有真值来源**：F 的诚实行为是 `missing`；M0 的现状是"生产者合成、消费者照收、成品不带标记"。这不是 F 包在撒谎，而是 M0 的资产流没有"合成"这一维信息。最小修复有两条：(a) C 在资产里加 `evidence_provenance: synthetic|real`，F 透传到 `features.v1.json` 并在表里加 `synthetic` 列或直接拒绝；(b) M1 改 SP 路由 `Print[P_Mulliken] Print[P_Loewdin] Print[P_MayerBond]`，并补 ORCA 格式解析器（或落 `.gbw → molden` 后复用 Multiwfn）。

---

## 5. 测试含金量

### 5.1 实跑结果

```text
$ .venv/bin/python -m pytest -q tests/test_v5_features.py tests/test_v5_ml.py
............................................................            [100%]
60 passed in 15.83s        # 另一次 -rs 运行 19.62s，同样 60 passed
```

- 分文件：`test_v5_features.py` **36 passed**（3.19s）；`test_v5_ml.py` **24 passed**（16.71s）。
- **0 skipped / 0 xfail**；两文件共 **394 条 assert**（159 + 235）。
- 依赖齐全：`requirements.txt:14-17` 已有 pandas/pyarrow/scikit-learn/openpyxl。

### 5.2 测的是逻辑，不是快照

有真实数值断言的例子：
- F1：HOMO=-0.4、LUMO=0.1、gap=0.5、中心电荷=-0.1、键级=1.90（`test_v5_features.py:1036-1043`）；CM5/MULLIKEN 都从 fchk 片段得 -0.10（`:1075-1086`）。
- F2：hit_ratio=2/3、span=0.4×627.509、preorg=0.2×627.509、距离 2.8/2.85…、角 150/120/170 均值（`:1152-1186`）；零命中时 ratio=0 且 preorg `zero_hits`（`:1189-1203`）。
- F3：势垒=0.4×627.509、反应能=-0.5×627.509、d1=1.9（`:1258-1272`）；manifest 非法→整个 step missing（`:1291-1329`）；step 级 TS 回退（`:1329-1362`）。
- F4：A/B 交换变号（`:1442-1480`）；净反应物配对（`:1497-1577`）。
- 零 QC：用 `sys.meta_path` 拦截 `rph_core.utils.qc_jobs` 导入，两次抽取结果逐表相等（`:1663-1690`）。
- T：B0 逐行等于"排除本折后的训练均值"重算（`test_v5_ml.py:527-541`）；MAE 与手算一致（`:544-554`）；覆盖率 18/23、6/7（`:445-446`）；`ln(12/88)` 符号与数值（`:642-644,673`）；`>20:1` 单侧约束 log(20)（`:645-658`）；无组泄漏（`:513-524`）；ablation 共享折指纹（`:615-630`）。

### 5.3 局限（含金量打折的地方）

1. **所有 fixture 都是合成的**：T 的工作簿在 `tmp_path` 用 openpyxl 现造（`test_v5_ml.py:116-148`）；F 的 fchk/NBO 是 11/22 行手写片段（`tests/v5_fixtures/features/README.md`）；XYZ/资产/manifest 全在 `tmp_path` 合成（`test_v5_features.py:311-344`）。**没有任何测试跑真实 ORCA `.out`、真实 `.gbw`、真实工作簿**（我另行只读验证了真实 ORCA 轨道解析与真实工作簿导入，见 §6）。
2. **F2 没有端到端**：M0 的 L2 profile 不产 `conformer_search`，demo 里 F2 全 `missing`；单测是合成的 L4 资产。
3. **"nopop 导致电荷缺失"这一最关键的真实场景没有测试**：测试覆盖的是"模型不可用→missing"（`:1058-1072`），不是"ORCA 有 `.out` 但没有电荷段"。
4. **`evaluate` 没进 M0**：`m0_demo.py` 只调 `import_workbook / fit_models / coverage_report`；`evaluation.v1.json` 仅单测覆盖。
5. **这些测试不在 CI 里**：`.github/workflows/ci.yml:44-49` 仍只跑 4 个 V4 文件；V5 的 60 个测试目前靠人工触发。

---

## 6. 端到端实测（只读）

### 6.1 M0 demo（仓库里现成的 `.v5_local/m0_demo`）

产物：`species 195 行 / path 36 / pair 6`，合计 237 行，**ok 91 / missing 146**，`qc_calls=0`。

| 观察 | 数值 | 解释 |
|---|---|---|
| F1 | **13/13 species 全 `ok`** | 电荷/键级/HOMO 全部来自 C 的合成 evidence，不是真实计算 |
| F2 | **130/130 全 `missing`（`no_conformer_asset`）** | L2 profile 无 `conformer_search`；F2 在 M0 端到端零产出 |
| F3 势垒/反应能 | 4/4 `ok` | 合成能量差（21.87–21.94 / −22.0 kcal 量级） |
| F3 成键距离 | **4/4 步、12/12 行 `missing`（`no_reaction_center_definition`）** | 复现缺陷：graph 的 `a_xyz_idx` 是 `None`，`int(edit.get("a_xyz_idx", edit.get("a")))` 抛 `TypeError` 被吞（`sources.py:546-548`）→ `step_forming_pairs` 返回空 |
| F3 manifest | 4/4 `unavailable` | `m0_demo.py:141` 未传 `work_dir`，相对路径落到仓库根 |
| 同上，传对 `work_dir` 后重跑（内存） | 4/4 **`valid`** | 证明映射/校验逻辑本身是好的，坏的是调用点 |
| F4 | 3 个主路径中 1 个配到竞争路径（2 行 `ok`），另 2 个各 2 行 `no_competition_path`（共 4 行） | `product_id=None`/`pathway_id` 手工注入后才成立 |

**结论**：M0 的"端到端"在文件层面是通的，但在**证据层面**只有"合成证据 → 真解析 → 真表格"；F2 为零、F3 距离为零、manifest 校验因调用点而零。这三项都不是设计意图。

### 6.2 真实工作簿（内存复跑，不落盘）

仓库内已无 `data/v5/`（`ls data` 无该目录）；工作副本在 `.v5_local/dataset/nitrone_3plus2_dataset_20261130.xlsx`（50 行，14,966 字节，SHA-256 `ec6ae00a…b40eaf` 与计划一致；`.v5_local/` 已 gitignore）。用它在内存里复跑：

```text
rows 50, header_check True, merged 28
observations 50
value_kind: point 41, non_reported 3, missing 3, two_step_total 1, upper_bound 1, not_determined 1
trainable(point,single) 41; groups 17; substrates 17; products 19; docs 15
dr rows 4: ['1:1', '>20:1', '>20:1', '12:88']
fit: status ok, 5 folds, fold sizes 14/10/9/9/8
B0: n=41, MAE 18.107 pp, macro 20.370 pp, 13 groups
B1: n=41, MAE 21.369 pp, macro 22.151 pp, 13 groups
B2/B3: intrinsic unavailable（feature_report.missing_reasons.intrinsic_features）
selectivity: status ok, n_point=2, n_bounds=2, SEL_B0 LOO MAE 1.992
```

- 标签/覆盖计数与计划 §2 **完全吻合**（50/47/17/19/41，另有 3 条 `n.r.`、3 条空、1 条两步、1 条上界、1 条 `n.d.`），说明 T 的导入器确实能读真实表。
- B0/B1 的 MAE 是**第一组真实数字**；但它们只是"训练折均值"和"条件 Ridge"，没有用到任何本征特征。
- 选择性的 `status="ok"` 是名义上的：只有 2 个点标签，LOO 均值预测退化为"用另一个点当预测"，MAE 1.992 就是两点间距本身；`>20:1` 的两条约束对均值预测均不满足（`satisfied_by_mean=False`）。**建议把阈值从 `>=2` 提到 `>=3` 或改为 `descriptive_only`**（`selectivity.py:256-257`）。

### 6.3 真实 ORCA 产物

```text
181/181 .inp 含 nopop
181/181 ORCA .out 可解析 ORBITAL ENERGIES（样例 HOMO -0.180678 / LUMO -0.028569 hartree）
0/362 .out 含 Mulliken/Loewdin/Hirshfeld/Mayer population 段
181 .gbw + 181 .property.txt 在盘；property.txt 无原子电荷
```

---

## 7. 五条判断：F/T 离"能用真数据跑出数字"还差什么

1. **差一个 M1 执行器，这是总闸。** F/T 都是只读消费者；它们的"真数据"完全取决于 C 的资产。当前 C 的 dry-run 用 `job_key` 合成一切（`planning/assets.py:110-318`），所以 F 的 91 个 `ok` 与 M0 里 B2/B3 的 3 条 OOF 都建立在合成证据上。没有真实 ORCA 能量，F/T 再正确也只能处理假数。
2. **差 F 与 V4 的桥（或让 C 把 V4 manifest 重新打包成 `qc_asset`）。** F 现在只认 `qc_asset.v1.json`；V4 的 S1 构象、S3/S4 结构、热化学、频率字段一个都没接。要么写"V4 manifest → qc_asset"适配器（推荐，C 侧一个模块），要么给 F 加一个 manifest 读取层——两条路都还没有。
3. **差电荷/键级的真实来源。** 要么在 SP 路由打开 `Print[P_Mulliken] Print[P_Loewdin] Print[P_MayerBond]` 并**补 ORCA 格式解析器**（现有解析器是 Gaussian fchk/NBO 形状），要么走 `.gbw → orca_2mkl → molden → Multiwfn`，要么正式承认这两列在 V5 阶段永远 `missing` 并从特征目录删除。三者必须选一个，不能维持"M0 合成、M1 静默缺失"的现状。
4. **差 F→T 的身份桥。** T 的 `substrate_id/product_id/pathway_id` 与 F 的 `entity_id` 没有映射规则；`observations.pathway_id` 永远 `None`。真实数据上 B2/B3 跑不出 OOF，消融（F1/F1+F2/+F3/+F4）也不会产生任何数字。需要 P/C 在 `structure_candidates` 或 `observations` 里落一份 `species_id ↔ substrate_id / pathway_id` 映射（或让 T 直接吃 graph 的身份）。
5. **差"不过度报告"的工程纪律。** F：合成值必须带标记（资产 `evidence_provenance` → `features.v1.json` → 表列）；`work_dir` 必须显式传（或在 API 里强制）；`step_forming_pairs` 的 `None` 回退要修。T：coverage 的"来源覆盖"恒 100%、"机理完成"在 `evidence_available=False` 时仍报 100%（`coverage.py:142-150`），选择性 2 点就报 `ok`——这三处在 M1 会被误读为"已完成"。修完上述 1–4 之后，这三处是最后一道可用性门槛。

---

## 附录：本次复现命令（均只读；真实工作簿复跑在内存完成，不写任何文件）

```bash
cd /home/xieningke/RPH

# 1) 两份 V5 测试
.venv/bin/python -m pytest -q tests/test_v5_features.py tests/test_v5_ml.py
# -> 60 passed

# 2) 真实工作簿导入 + B0/B1（不落盘）
.venv/bin/python - <<'PY'
from pathlib import Path
from rph_ml.workbook import read_workbook
from rph_ml.observations import build_observations
from rph_ml.baselines import fit_core
obs = build_observations(read_workbook(Path('.v5_local/dataset/nitrone_3plus2_dataset_20261130.xlsx')))
r = fit_core(obs, None)
print(r['status'], r['n_trainable'], r['folds']['fold_id'].nunique())
print({m: (v['n'], round(v['mae_pp'], 3)) for m, v in r['metrics']['models'].items()})
PY

# 3) 真实 ORCA 产物核对
.venv/bin/python - <<'PY'
from pathlib import Path
from rph_features import charge
p = Path('Output/_smoke_s1/S1_ConfSearch/precursor/ranking/conf_0001/conf_0001_2b3478c5.out')
print(charge.read_orca_orbital_energies(p))   # -> 真实 HOMO/LUMO
PY

# 4) M0 demo 复核（仓库里已有产物；若要重跑会写 .v5_local）
.venv/bin/python - <<'PY'
import json, pandas as pd
idx = json.load(open('.v5_local/m0_demo/f/features.v1.json'))
print(idx['missing_summary'])
print(pd.read_parquet('.v5_local/m0_demo/f/path_features.parquet').groupby('feature_id')['status'].value_counts())
PY
```

---

*报告完。本报告为只读审计产物；除本文件外未修改任何仓库内容，未启动 QC，未提交。*
