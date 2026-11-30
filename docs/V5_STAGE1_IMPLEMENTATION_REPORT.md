# ReactionProfileHunter V5 第一阶段实现报告

**版本基线**：`main @ 3abbaec`（v4.0.1）+ V5 计划/契约提交；V5 包版本 `5.0.0-stage1`。
**对应计划**：[`RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](RPH_V5_STAGE1_DEVELOPMENT_PLAN.md)。
**实现契约**：[`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md)。
**完成日期**：2026-11-30。

本报告记录 V5 第一阶段（硝酮 [3+2] 全表机理计算与训练）**代码层**的完成情况：
四个开发 Agent（P/C/F/T）的包、CLI、版本化交换格式、M0 集成样例、真实工作簿
审计与 V4 回归修复。真实 L4/L2/L3/L1 量子化学作业需要 WSL/HPC 上的
CREST/GFD2-xTB/ORCA，本期只交付可离线验证的执行框架与 dry-run 证据，属于
计划中明确的 M1 前置。

---

## 1. 交付概览

| 所有者 | 包 | 内容 | 测试 |
|---|---|---|---|
| 契约 | `rph_core/v5/contracts.py` | schema 版本、规范 JSON/哈希、枚举、三张特征表/观测表列契约、artifact 校验器 | `tests/test_v5_contracts.py`（15） |
| **P** | `rph_core/v5/mechanism/` | `compile_graph()`、物种/基元步/路径编译、守恒与原子映射检查、内容哈希、`reaction_graph.v1.json`、`rph-p compile` | `tests/test_v5_mechanism.py`（32） |
| **C** | `rph_core/v5/planning/` | V5 L4/L3/L2/L1 profile、`plan_jobs()`/`run_pending()`、SQLite 作业台账（幂等/租约/重试/resume）、`qc_asset.v1.json`、证据校验、`rph-c plan/run/resume` | `tests/test_v5_planning.py`（32） |
| **F** | `rph_features/` | F1–F4 独立特征包、缺失语义与来源资产、`species/path/pair_features.parquet` + `features.v1.json`、`rph-f extract` | `tests/test_v5_features.py`（36） |
| **T** | `rph_ml/` | 工作簿导入（合并单元格/标签分类/来源审计）、`observations/fold_assignments/oof_predictions.parquet`、B0–B3、选择性、消融、覆盖、`rph-t import-workbook/fit/evaluate/coverage` | `tests/test_v5_ml.py`（24） |
| lead | `bin/rph-p|c|f|t`、`scripts/v5/{m0_demo,audit_workbook}.py`、`tests/test_v5_m0_integration.py`、`config/defaults.yaml` 的 `v5:` 段、文档 | M0 集成、真实工作簿审计、V4 回归修复 | M0（8）+ 既有 V4（59） |

合计新增 **147** 条 V5 测试；M0 集成测试 8 条；原 V4 指定回归集从
`55 passed, 4 failed` 修复为 **59 passed**；CI 门禁 5 文件 42 passed。

## 2. 交换格式（已冻结，实现由 `contracts.py` 校验）

```text
P  rph-p compile  → reaction_graph.v1.json        （物种/基元步/路径/来源定位/内容哈希）
C  rph-c plan/run → obligations.json + qc_asset.v1.json + run_manifest.v1.json + job_state.sqlite
F  rph-f extract  → species_features.parquet / path_features.parquet / pair_features.parquet
                    + features.v1.json（feature_version、profile_id、missing_summary）
T  rph-t import   → observations.parquet + structure_candidates.v1.json + coverage.v1.json
   rph-t fit      → fold_assignments.parquet + oof_predictions.parquet + models.v1.json
                    + selectivity.v1.json
```

**共享 ID 与版本**：四份资产都带 `schema_version`；P 的 `graph_id`/`species_id`/
`pathway_id` 贯穿 C→F→T；C 的 `profile_id`/资产 `asset_id` 贯穿 F→T；T 的
`source_row_id`/`observation_id` 贯穿全表回查。单位统一在契约
（`hartree`、`kcal/mol`、`angstrom`、`percent`、`dimensionless`）。

## 3. 各线实现要点（对照计划）

### P · 化学定义与 S0（计划 §4）

- `compile_graph(structure_candidates, approved_edits, template="[3+2]")` 维护
  “原始前体 → 活性物种 → 基元步骤 → 产物”角色链；从共享 atom-map 空间推导
  键编辑（`form/break/change_order`），`[3+2]` 模板要求两条 `form`（经典协同
  两条新 σ 键）。
- 检查：分子式守恒、总电荷、多重度、原子映射唯一性、成键前后/键级变化；
  不守恒/未核定行进入 `review.unresolved` / `review.divergent_pairs`，
  **不伪造边**。双产物行（#31 型）产生两条 pathway，双反应物行（#24–28 型）
  保留两个反应物，原位/脱保护/氧化还原行（#33/#34 型）只把
  active-species→product 记为守恒边，前体通过 `origin` 分层。
- 只用显式产物结构确认分支；dr 数值/major-minor 不作分支证据。
- `content_hash` 排除 provenance/source/review/timestamp，改标签/来源备注
  哈希不变；`resolve_peb_forming_bonds` 在生成 PEB 输入前被调用（单测断言）。
- `species_id` 保留编辑声明值，跨行相同结构不去重（由 C/F 以 `identity_hash`
  判化学身份）。

### C · S1–S4 与真实计算（计划 §5）

- 独立 V5 `profile_id`（如 `v5_L2_r2scan3c_irc_v1`），方法/基组全部来自
  `config/defaults.yaml` 新增 `v5:` 段，未改动任何 V4 键与 V4 profile。
- `plan_jobs(graph, profile)`：先物种再逐路径逐基元边展开 obligation，
  `job_key` 由规范哈希决定（同输入逐字节一致）。L2 覆盖 R/INT/P 的
  geometry_opt+freq、每 step 的 **ts_opt + TS frequency + 双向 IRC + 同几何
  bridge SP（wB97X-3c）**；L4 覆盖 conformer_search + ranked SP；L3 覆盖
  XTB2 OptTS/NumFreq + r²SCAN-3c EnGrad/SP；L1 覆盖 wB97X-D4/def2-SVP 精修 +
  双杂化 SP。
- `run_pending(..., executor=None)` 默认 **dry-run**：不启动任何 QC 进程，
  按 obligation 生成 `qc_asset.v1.json`（相对路径、几何/方法/单位/证据、
  确定性合成能量与结构证据、最小 `refinement_manifest.v1`）；SQLite 台账保证
  唯一键幂等、单写者租约、重试、`resume` 只补 pending/failed；失败隔离；
  总核数/内存限流。真实执行适配器只做可执行文件存在性检查（本期不跑）。
- 证据校验：minimum 0 虚频、TS 恰 1 个目标虚频、IRC 双向端点身份、能量单位、
  文件相对路径；S4 失败以 superseded 表达、不覆盖可用 S3 资产。

### F · 独立本征特征（计划 §6）

- F1 电子结构（HOMO/LUMO、中心电荷、键级，固定原子身份/方法/单位/自旋）、
  F2 构象系综（相对能、几何规则命中比例、预组织能）、F3 路径（ΔE‡、ΔE、
  TS 成键距离/异步性/虚频/端点）、F4 竞争（固定 A/B 的 ΔX_AB，交换变号）。
- 数据源以 `qc_asset.v1.json` 结构化字段为主，原始 QC 文件解析为可选增强；
  缺失一律 `status="missing"` + 明确 `reason`（`no_conformer_asset`、
  `zero_valid_conformers`、`missing_ts_asset`、`energy_reference_mismatch`、
  `no_competition_path` 等）；不写实验温度布居/Gibbs/测量值。
- graph 无 TS species 时回退到 **step 级 TS 资产**算 ΔE‡（与 reactants 同
  method/level/reference/profile）；manifest 缺失时以结构化证据降级。
- F4 竞争对按反应物化学身份（identity_hash→InChIKey→canonical SMILES）配对；
  多步路径级 ΔE‡ 按各步求和（`aggregation=sum_of_step_barriers`）。
- 重提取 QC 调用次数恒为 0（单测断言不 import/调用 `qc_jobs` 执行路径）。

### T · 全表标签、产率、选择性与消融（计划 §7）

- 工作簿导入：Sheet1、表头第 2 行、数据 3–52 行 11 列；显式展开 Excel 声明的
  28 个合并区域并保留锚点/原始单元格/数字格式/来源位置；`0.41→41%`（只转换
  一次）、`<10%`→上界、`n.r.`→non_reported、`n.d.`→not_determined、空→missing、
  `54%（2 steps）`→two_step_total；两步/单品/混合物口径分开；dr 保留原始顺序
  与单侧界（1:1、>20:1、12:88）。
- 观测/标签/覆盖：`observations.parquet` 列严格按契约；`coverage.v1.json` 报
  来源覆盖、机理完成分母、未定项、训练观测/底物/文献数。
- 分组折：按核准活性底物身份冻结外层折（双组分保留组合），同实验全部产物/
  路径同折、重复条件同折，inner folds 只在 train 内分组；无泄漏。
- 训练：B0 训练折均值、B1 条件 Ridge、B2 本征 Ridge、B3 本征 Ridge + 条件
  Ridge 残差；预处理只在训练折拟合；OOF 逐观测；指标为百分点 MAE、底物宏
  平均 MAE、逐组残差；消融 F1/F1+F2/+F3/+F4 固定同折；选择性 `ln(A/B)` +
  单侧约束。
- 来源/实验编号/QC 成败/筛选决策不作为特征。

## 4. 验证结果

### 4.1 单元/契约测试

| 测试文件 | 结果 |
|---|---|
| `tests/test_v5_contracts.py` | 15 passed |
| `tests/test_v5_mechanism.py` | 32 passed |
| `tests/test_v5_planning.py` | 32 passed |
| `tests/test_v5_features.py` | 36 passed |
| `tests/test_v5_ml.py` | 24 passed |
| `tests/test_v5_m0_integration.py` | 8 passed |

### 4.2 M0 集成（`scripts/v5/m0_demo.py`，dry-run，无 QC）

```text
P graph      : 13 species, 4 steps, 4 pathways（row_005 无核定编辑 → unresolved）
C profile    : v5_L2_r2scan3c_irc_v1 / L2, 76 obligations → 76 assets
C job types  : geometry_opt 13, frequency 17, single_point 34, peb_scan 4, ts_opt 4, irc 4
F features   : 195 species / 36 path / 6 pair rows, qc_calls=0
F barriers   : ok=4 missing=0, competition ok=2
T trainable  : 3 observations，MAE(pp) B0=6.50 B1=4.64 B2=6.50 B3=4.64
T coverage   : 5/5 source rows
```

M0 退出条件（计划 §8）：一条分子内/分子间路径、一组条件复用、一对已核准竞争
路径能从来源行追到（dry-run）输出；四方共用同一 IDs/单位/schema；`resume`
不重复计算。

### 4.3 真实工作簿审计（计划 §2 数字核对）

文件 `[3+2]dataset-20261130.xlsx`，SHA-256
`ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf`（14,966 字节，
与计划所记一致；本地产物写 `.v5_local/`，不入库）：

| 审计项 | 结果 | 计划 §2 |
|---|---|---|
| Sheet1 数据区 | 50 行 × 11 列（第 3–52 行） | 50 行 |
| 实验编号 | 47 编号 + 1 无编号（第 52 行） | 一致 |
| 合并区域 | 28 | — |
| 底物 SMILES / 点号拆分组分 / 结构对 | 17 / 19 / 19 | 17 / 19 / 19 |
| DOI | 15 个非空去重值 | 15 |
| 产率 | 41 普通数值 + 1 两步总产率 + 1 上界 + 3 n.r. + 1 n.d. + 3 空 | 一致 |
| dr | 仅 #25–28：1:1、>20:1、>20:1、12:88 | 一致 |
| RDKit 分子式预检 | 19 对均可解析，8 对两端分子式不同 | 一致 |

导入结果（本地）：50 条观测、41 个可训练点标签、17 组/15 文献（13 组、12 DOI
有可训练标签）、来源覆盖 0.82。

### 4.4 V4 回归

计划 §8 的 5 个测试文件由 `55 passed, 4 failed` 修复为 **59 passed**；根因是
测试用 `object.__new__(V4Orchestrator)` 构造后缺少 `rerun_failed_s3`/
`rescue_only` 属性，修复集中在测试构造方式，未改变 V4 生产行为。CI 门禁
（`test_v4_protocol_contract/checkpoint/stage_calculator/ui`）42 passed。

全仓对照（排除在本机导致解释器退出的 `tests/test_stale_recovery.py`，见 §5.6）：

| 工作树 | 结果 |
|---|---|
| 基线（`HEAD` 纯净 worktree） | 472 passed, 11 failed |
| 本次改动 | **623 passed, 7 failed** |

新增 151 条通过测试（V5 147 条 + 修复的 4 条）；剩余 7 个失败在基线中同样存在
（`test_fidelity_profile` 的 `irc_max_iter` 配置漂移、`test_qc_hessian_rendering`
的 IRC job spec、`test_status_pid_heartbeat` 子进程回调、`test_v4_p4p5_structure_identity`
×2、`test_v4_p7p8_conditions_observability`、`test_v4_s1_full` —— 均与本 V5
改动无关，属当前仓库/环境既有问题，未在本次范围内修改）。


## 5. 与计划/目标的差距（明确非本期）

1. **真实 QC 未执行**：无 ORCA/CREST/xTB/WSL 环境，L4/L2/L3/L1 的真实作业、
   真实 IRC 端点、频率与能量均由 dry-run 合成证据替代；`run_pending` 已预留
   真实执行器接口（只做可执行文件检查），M1 时在 WSL/HPC 接入
   `rph_core.utils.qc_jobs` 即可。
2. **真实训练结果未产出**：训练管线已在合成观测/特征上验证；真实全表的
   L4/L2 资产需要先完成真实计算，产率模型的真实 MAE/选择性结论留待 M1。
3. **P 的化学核定仍是人工输入**：`approved_edits.v1.json` 记录人工/审计核定的
   活性物种、端点与键编辑；计划 §4 的“逐组排工”表仍是人工化学判断，工具只负责
   编译、守恒检查与缺口清单（row_005 类未核定项会阻断“全表机理完成”声明）。
4. **物种不去重**：跨编辑相同结构保留不同 `species_id`，C/F 以
   `identity_hash` 判化学身份；缓存与覆盖报表在 M2 滚动全表时可再收敛。
5. **dry-run 证据是合成值**：能量/虚频/端点用于契约与流水线联调，**不得**用于
   科学结论。
6. **全量 pytest 在本机中途崩溃**：与本次改动无关（基线 worktree 同样在约
   55% 处退出，疑为某个依赖环境/长时间测试导致解释器退出）；V5 与 V4 相关
   测试文件均单独全绿。

## 6. 复现命令

```powershell
# 环境（仓库根下已建好，勿重装）
$py = ".\.venv\Scripts\python.exe"

# V5 测试
& $py -m pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py `
    tests/test_v5_planning.py tests/test_v5_features.py tests/test_v5_ml.py `
    tests/test_v5_m0_integration.py

# V4 回归 + CI 门禁
& $py -m pytest -q tests/test_s0_record_restore.py tests/test_v4_atom_mapping_contract.py `
    tests/test_atom_mapping_peb.py tests/test_v4_variant_orchestration.py tests/test_orca_irc.py

# M0 集成 demo（dry-run，无 QC）
& $py scripts/v5/m0_demo.py --out .v5_local/m0_demo

# 单模块 CLI
& $py -m rph_core.v5.mechanism.cli compile --candidates tests/v5_fixtures/m0/structure_candidates.v1.json `
    --edits tests/v5_fixtures/m0/approved_edits.v1.json --template "[3+2]" --out .v5_local/p
& $py -m rph_core.v5.planning.cli plan --graph .v5_local/p/reaction_graph.v1.json --level L2 --out .v5_local/c
& $py -m rph_core.v5.planning.cli run --graph .v5_local/p/reaction_graph.v1.json `
    --obligations .v5_local/c/obligations.json --out .v5_local/c/run --dry-run
& $py -m rph_features.cli extract --graph .v5_local/p/reaction_graph.v1.json `
    --assets .v5_local/c/run/qc_asset.v1.json --out .v5_local/f
& $py -m rph_ml.cli import-workbook --workbook <workbook.xlsx> --out .v5_local/t/import
& $py -m rph_ml.cli fit --observations .v5_local/t/import/observations.parquet `
    --features .v5_local/f --out .v5_local/t/fit

# 真实工作簿审计（只读；产物写 .v5_local/）
& $py scripts/v5/audit_workbook.py "<workbook.xlsx>" --out .v5_local/audit
```

## 7. 下一步（M1 建议顺序）

1. 在 WSL/HPC 上确认 CREST 3.0.1 / GFD2-xTB 6.6.1 / ORCA 6.1.1 可用，接
   `run_pending` 的真实执行器（`rph_core.utils.qc_jobs`），先跑 #3 型分子内
   端到端 L2，再补 L3/L1 锚点。
2. 用真实工作簿的 `structure_candidates.v1.json` 逐组补 `approved_edits`
   （优先 #3、#10–23、#24–28、#31），审核 row_005/第 52 行等未定项。
3. 首批真算完成后按「待算边数 × 实测每边成本 ÷ 并发」估算全表资源；用真实
   资产重跑 F/T，冻结折与 OOF，给出中期 MAE/选择性结论。
4. 补 `V5_ACCEPTANCE` 验收：来源覆盖与机理完成两张清单对账后再宣布全表完成。
