# RPH-P Minimal V1.0 — 交付与验收报告

对应计划：《RPH-P Minimal V1.0 多 Agent 开发与验收清单》
（`docs/RPH_P_Minimal_V1_Parallel_Development_and_Acceptance.md`）。

| 项目 | 值 |
| --- | --- |
| 集成分支 | `rph-p/minimal-v1`（基于 `main @ a09e849`） |
| Wave 0 契约提交 | `f11aca8` → 契约修订 2 `812ef97` → `76547dc`（冻结夹具） |
| 规则版本 | `rph-p-minimal-rules-1.0.0`（`RULE_SET_VERSION`） |
| 新测试 | **189 passed / 0 failed**（7 个文件，见 §3） |
| 回归门 | V5 **102 passed**、V4 **40 passed**（1 条既有 Pydantic 提示）、`check_imports` **PASSED** |
| 真实数据 | 硝酮 50 行 → 19 组结构对；历史 20 行 → 12 组结构对（目标分母 39 的登记口径见 §5） |
| 结论 | Wave 0/1/2/3/5 **签收**；Wave 4 L1 工程接通 + nitrone L2 子集通过，`[4+3]` 与 L3 记录**数据/规则阻塞**（§6） |

---

## 1. 交付形态

沿用既有 `rph-p` 入口，在 `rph_core/v5/mechanism/minimal/` 下新增六个确定性工具、
规则包、兼容投影与批处理；CLI 新增
`inspect / transform / identify / dissipation / compile --minimal / validate / run`，
既有 `map`、`compile --candidates --edits` 行为不变。

| 工具 | 模块 | 输入 → 输出 |
| --- | --- | --- |
| `inspect_reaction(record, *, mode)` | `minimal/inspect.py` | 结构记录 → `rph_p_inspection.v1` |
| `transform_species(record, inspection, *, mode, rule_id)` | `minimal/transform.py` | → `rph_p_species_candidates.v1` |
| `identify_center(species_candidates, *, mode)` | `minimal/center.py` | → `core_reaction_graph.v1` |
| `enumerate_dissipation(core, inspection, candidates)` | `minimal/dissipation.py` | → `dissipation_spec.v1` |
| `compile_graph(core, dissipation, candidates)` | `minimal/compile.py` | → `completed_reaction_graph.v1`（含三份规格） |
| `validate_reaction(graph)` | `minimal/validate.py` | → `rph_p_validation.v1`（独立重放审计） |

支撑件：`minimal/models.py`（冻结 schema/哈希/校验器）、`minimal/rules.py`（规则信封与
内容哈希）、`minimal/molecule.py`（canonical 原子序/AtomUID/成键重放/等价签名）、
`minimal/compat.py`（READY/已审计图 → `reaction_graph.v1`，供既有 RPH-C 规划器）、
`minimal/api.py`（六个冻结签名 + `run_record` 批处理）、`rph_core/v5/mechanism/cli.py`。

规则包：`minimal/rules/`
- `nitrone_3_2.yaml` — `nitrone_3_2_direct@1.0.0`（verified；inter/intramolecular，
  re/si，regio 双取向，2 个新 σ 键）
- `oxyallyl_4_3.yaml` — `oxyallyl_4_3_furan@0.9.0`（核心步 verified / 活化接口 provisional）
- `activation.yaml`、`postprocessing.yaml`（B 的缺失物种恢复与后处理规则）
- `dissipation.yaml`（D 的六类一阶外围耗散）

Skill：`skills/rph-p-minimal/SKILL.md`（正常、可恢复缺口、超规则异常三类用法）。

## 2. 每个 Agent 的交付（均已合入集成分支）

| Agent | 分支 | 提交 | 独占文件 |
| --- | --- | --- | --- |
| A 反应中心执行器 | `rph-p/rcc` | `76a2841`、`0ebce7f` | `minimal/molecule.py`、`minimal/center.py`、`tests/test_rph_p_center.py` |
| B 缺失诊断与恢复 | `rph-p/recovery` | `b3cac84` | `minimal/inspect.py`、`minimal/transform.py`、`rules/{activation,postprocessing}.yaml`、`tests/test_rph_p_recovery.py` |
| C 化学规则 | `rph-p/core-rules` | `d6801b9`、`370774d` | `rules/{nitrone_3_2,oxyallyl_4_3}.yaml`、`rules/README.md`、`tests/test_rph_p_core_rules.py` |
| D 耗散与编译 | `rph-p/dissipation-graph` | `fe6229f` | `minimal/dissipation.py`、`minimal/compile.py`、`rules/dissipation.yaml`、`tests/test_rph_p_compilation.py` |
| E 独立审计与基准 | `rph-p/audit` | `e571a88` | `minimal/validate.py`、`tests/test_rph_p_validation.py`、`tests/rph_p_fixtures/audit/`、`scripts/v5/benchmark_rph_p_minimal.py` |
| 集成负责人 | `rph-p/minimal-v1` | 契约与集成提交见 `git log` | `models/api/rules/compat/cli`、`tests/test_rph_p_contract.py`、`tests/rph_p_fixtures/*`、`tests/test_rph_p_minimal_integration.py`、Skill、smoke/benchmark 脚本 |

合并顺序：契约 → D → A → C → B → E（每个合并后均重跑全量最小内核 + V5 子集）。

## 3. 测试与验收证据

```powershell
$py = '.\.venv\Scripts\python.exe'
$t  = Join-Path (Get-Location) ('.v5_local\pytest-rphp-' + [Guid]::NewGuid().ToString('N'))
& $py -m pytest -q --basetemp $t tests/test_rph_p_contract.py tests/test_rph_p_center.py `
    tests/test_rph_p_core_rules.py tests/test_rph_p_compilation.py tests/test_rph_p_recovery.py `
    tests/test_rph_p_validation.py tests/test_rph_p_minimal_integration.py
# -> 189 passed
& $py -m pytest -q --basetemp $t'-v5' tests/test_v5_contracts.py tests/test_v5_mapping.py `
    tests/test_v5_mechanism.py tests/test_v5_planning.py tests/test_v5_m0_integration.py
# -> 102 passed
& $py -m pytest -q --basetemp $t'-v4' tests/test_v4_protocol_contract.py `
    tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
# -> 40 passed, 1 warning（既有 Pydantic 提示）
& $py scripts/ci/check_imports.py rph_core      # -> PASSED
```

| 测试文件 | 数量 | 作用 |
| --- | --- | --- |
| `test_rph_p_contract.py` | 50 | Wave 0 冻结契约：schema/哈希/规则信封、兼容投影、六工具签名、夹具 |
| `test_rph_p_center.py` | 12 | 反应中心：位点/区域/立体/分子内枚举、重放、等价、predict/explain 一致性 |
| `test_rph_p_core_rules.py` | 16 | 化学规则：独立 RDKit 重构、SMARTS 反例、真实数据分母与家族审计 |
| `test_rph_p_compilation.py` | 25 | 耗散六类/三阶段、二分图闭合、三份规格、突变与决定性 |
| `test_rph_p_recovery.py` | 22 | 缺失诊断、缩合/氧化恢复、原子来路、负例 |
| `test_rph_p_validation.py` | 51 | 独立审计：六类故障注入、重放、基准比率与确定性 |
| `test_rph_p_minimal_integration.py` | 13 | Wave 1–5 跨工单验收（见下） |

### Wave 0 · 契约与基线（签收）
- 冻结可导入类型与 8 个 payload schema、状态语义、AtomUID/canonical 原子序约定、
  规则信封与内容哈希、核心规则内容 schema（`docs/RPH_P_MINIMAL_V1_CORE_RULE_SCHEMA.md`）。
- 5 份合成夹具 + 生成器：直接硝酮、缺失活性物种、同产物异路径核心图、
  带外围耗散的完整图、fixtures 清单（`scripts/v5/build_rph_p_minimal_fixtures.py`）。
- `core_graph_hash`/`completed_graph_hash` 只依赖化学内容；契约修订 2 将
  step 级 `charge_changes` 纳入哈希，关闭“N⁺/O⁻ 中和不进哈希”的完整性缺口。
- 基线核对：V5 102 / V4 40 / import 检查通过（与计划记录一致）。

### Wave 1 · 直接硝酮最短闭环（签收）
- 冻结 `species_candidates_direct.json` → `identify_center`：**READY，2 条路径、1 个产物**
  （re/si，各 2 个新成键；同一产物两条进攻路径独立保留）。
- 重放证据：每条 step 由 `molecule.replay_step` 从反应物独立重建产物，元素/电荷守恒
  （含 step 电荷变化）。
- PREDICT/EXPLAIN：`core_graph_hash` 相同、path_id 集合相同；EXPLAIN 记录
  `evidence.match`（立体未定产物按 connectivity 判断）。
- 兼容投影 + L3 规划：**2 个不同 `ts_opt` job_key、2 个 `peb_scan`**，端点物种资产复用。
- 负例：元素/电荷破坏、非双射原子映射、旁观骨架改动、旁观立体翻转、错误产物/映射
  均被独立审计阻断（`validate_reaction(valid=False)` 或契约拒绝）。

### Wave 2 · 诊断、恢复与第二家族（签收，[4+3] 有数据阻塞）
- 原位缩合记录：`inspect` → `NEEDS_COMPLETION` + `MISSING_ACTIVE_SPECIES`
  （EXPLAIN 另报 H2O 元素差）→ `transform`（`nitrone_condensation@1.0.0`）恢复的
  活性物种与冻结核心图的 nitrone **species_id 完全一致**（`sp_6f30ccc74518`），
  保留前体原子来路与水副产物 → `identify` READY → `validate` valid。
- 直接记录 transform 与冻结 `species_candidates_direct.json` 一致；预测时注入结果字段被拒绝。
- `oxyallyl_4_3`：核心规则在同一执行器接口下独立重构 **17/17** 条历史呋喃去芳构化
  反应的连接性；家族审计 17 confirmed / 3 out-of-scope（二烯系）且 3 条硝酮待核。
  但历史记录是 **allenamide 前体**，缺少 `allenamide → 2-oxyallyl` 的
  `kind: transform` 活化规则，因此该家族尚不能从原始记录进入流水线（见 §6）。

### Wave 3 · 耗散与完整反应图（签收）
- 六类一阶损失全部有结构触发与证据等级：`EXPLICIT_EDGE`（缩合生成损失，通过元素守恒）、
  `HYPOTHETICAL_EDGE`（活性物种损失/非核心竞争，pending）、`EFFECTIVE_CHANNEL`
  （产物降解/逆过程，仅描述符槽位）。DIRECT 激活关闭生成损失掩码。
- 完整图：物种/反应节点/方向/计量引用闭合；每个批准核心路径一条 `FULL_CORE_PES`，
  同产物异进攻路径各自独立；外围通道 `DESCRIPTOR_ONLY` / `NO_COMPUTE`。
- `model_spec`：冻结 `Y_base = P_target × exp[-(L1+L2+L3)]`、`Ls = ms·softplus(bs+wsᵀzs)`、
  固定三阶段、分母集合（同一反应物参考态 + 平行竞争）、掩码与参数名；分母不一致时
  分组 + 诊断，不合并。
- 突变：假设边当显式 PES、重复扣损、不同参考态并入同一分母、未验证路径进入 C、
  两条异进攻路径误合并均被阻断；温度/溶剂/产率变化不改变核心哈希与工单键
  （重跑批次产物逐字节一致，L3 job_key 一致）。

### Wave 4 · 真实数据验收（L1 工程接通；L2 部分；L3 记录阻塞）
- 本地数据集构建：`scripts/v5/build_rph_p_real_dataset.py`
  - 硝酮工作簿（外部 `[3+2]dataset-20261130.xlsx`，50 来源行）：**19 组**结构对
    （向前填充结构列 + 按 canonical (底物,产物) 去重；31 行为条件/收率重复）。
  - 历史清洗集（20 行）：**12 组**结构对（按 canonical 对去重；原始 20 条记录全部登记）。
  - 机器可读台账：`.v5_local/rph-p-minimal/realdata/row_audit.json`。
- 最小引擎实跑（`rph-p run`，31 条记录，坏记录不中断）：
  `READY=11 / REVIEW_REQUIRED=1 / UNSUPPORTED=19`，零静默失败、零 INVALID 崩溃；
  nitrone 家族 11/19 READY，且这 11 条与 C 的化学审核“已确认重构”集合一致；
  剩余 7 条为需要前置活化（O-silyl oxime、NH₂OH/MeNHOH 缩合、Zn 还原、H₂O₂/Na₂WO₄ 氧化），
  1 条 `jacs.5b04686` 待核；`[4+3]` 12 条全部 `UNSUPPORTED`（缺活化 transform）。
- 基准报告（`scripts/v5/benchmark_rph_p_minimal.py`）：
  - 合成夹具：`ready_over_inputs = 4/4 = 1.000`，
    `correct_ready_over_verified_in_rule_total = 4/4 = 1.000`，
    `enumerated_goldens_over_registered_goldens = 8/8 = 1.000`；
  - 真实合并集：`ready_over_inputs = 11/31 = 0.355`（nitrone 11/19），
    `correct_ready = 11`（对已确认重构集合），错误映射接受 0、READY 不守恒 0、
    未授权骨架改变 0、声明范围内漏枚举 0；
  - 单例映射耗时（工具总耗时，非 QA 计算）：median ≈ 0.107 s，P95 ≈ 0.186 s，max ≈ 0.189 s
    （31 例；未做预热/多硬件标定，不宣称达成 50 ms 优化目标）。
  - 旧 Cleaner 对照：冻结 `.v5_local/audit/audit_report.v1.json`（工作簿 sha256
    `ec6ae00a…`，50 行/19 结构对）作为历史基线登记；旧入口不可复跑，指标标记不可比。
- L1 代表体系：直接硝酮（S01 类）完成“核心图 → C 工单”接通；原位缩合（S02 类）
  完成诊断→恢复→核心图→三份规格→审计。真实 QC 计算未执行（见 §6）。
- L3 记录：50 条来源行尚未建立 `source_row_id → system_id → path/product → observation`
  全量可追溯台账（仅工作簿审计 + 19/12 结构对台账），模型 R0–R3 未运行。

### Wave 5 · Skill 与旧入口切换验收（签收）
- `skills/rph-p-minimal/SKILL.md` 覆盖正常直接环加成、可恢复缺口、超规则异常三类路径，
  按 `inspect → transform（需要时）→ identify → dissipation → compile → validate`
  输出证据，未解决项写 `unresolved.jsonl`，新规则走人工批准 + 测试。
- 批处理：`rph-p run dataset.json --mode … --output …` 对 3 条夹具记录与 31 条真实记录
  均写出 `inspection/species_candidates/core_graph/dissipation/completed_graph/
  validation/unresolved` 与 `run_summary.json`；重跑逐字节一致、L3 job_key 一致。
- 旧入口：`rph-p map`、`rph-p compile --candidates --edits` 行为保持，V5 回归通过；
  默认切换尚未执行（需真实数据基准与使用方兼容测试签收后再切）。

## 4. 零容忍指标（Wave 4 口径）

| 指标 | 结果 |
| --- | --- |
| 错误映射被接受 | 0（审计重放 + 映射双射检查；6 类故障注入全部阻断） |
| READY 图不守恒 | 0（元素/电荷/自旋逐 step 校验） |
| 未授权的骨架改变 | 0（旁观原子/键不变性检查） |
| 已声明搜索范围内漏枚举 | 0（合成黄金路径 8/8；真实数据在已验证规则子域内 0 漏枚举） |
| 静默失败 | 0（所有未解决项落 `diagnostics`/`unresolved.jsonl`；批处理继续） |
| 运行时 Agent 调用 | 0（六个工具确定性、无网络/无 LLM 调用） |
| 决定性 | 重跑产物逐字节一致（夹具批与真实批均验证） |

## 5. 目标分母 39 的登记口径

| 家族 | 原始记录 | 去重后结构对 | 已验证规则内 | 本水线 READY | 说明 |
| --- | --- | --- | --- | --- | --- |
| 硝酮 [3+2] | 50 来源行 | 19 | 11 已确认 / 3 待核 / 5 需前置活化 | 11 | 直接（含分子内）缩合环加成 |
| 氧烯丙基 [4+3] | 20 历史记录 | 12 | 17 confirmed（核心步重构）/ 3 超范围 | 0（流水线） | 缺 allenamide→oxyallyl 活化 transform |
| 合计目标 | — | 31 结构对（计划口径 19+20=39 条记录） | — | 11 | 余量均有明确原因 |

注：计划中的 39 为“19 组硝酮 + 20 条 [4+3] 记录”的记录级目标；本报告同时给出结构对
去重后的实际运行分母（31），避免把条件重复行当作独立化学体系。

## 6. 已知缺口与后续工作

1. `[4+3]` 活化链缺失：需新增 `kind: transform` 的 allenamide→2-oxyallyl（含 DMDO
   环氧化/开环）规则并通过化学审核，才能把 12 条历史结构对送入流水线；核心步规则
   已可独立重构 17/17 条连接性。
2. 硝酮 7 条需前置活化（缩合/氧化/还原）的记录只登记了规则方向；其中
   `jacs.5b04686` 与 `orglett.9b01184` 待原文核对后方可入黄金集。
3. 耗散 Stage‑2 显式化：缺少守恒的损失产物，活性物种损失/非核心竞争仍为
   `HYPOTHETICAL_EDGE`；多步活化路线只会报 coverage gap，不枚举。
4. 人审台账未接入基准比率：`correct_ready/human_reviewed_ready` 分母当前为 0/未核实，
   基准报告如实标 null；需要 Review Workbench 侧登记人审 READY 集合。
5. 真实 QC 与 L3 模型：L1 代表体系只做到工程接通；真实计算（目标虚频、双向 IRC、
   资产哈希）与 R0–R3 模型对比未运行；50 来源行 → 观测的完整关联仍待 L3 台账。
6. 性能目标：50 ms P95 为常规映射优化目标；当前单例端到端（含六工具）P95 ≈ 186 ms，
   未做预热/样本标定，不可与映射器单项指标直接比较。
7. 规则/契约演进：`rules.default_rules_dir()` 目前由各工具自持 `RPH_P_RULES_DIR`
   覆盖（行为一致）；建议后续把 env 覆盖收敛到 `rules.py`，并把 dissipation 规则
   内容校验上移为冻结校验器。

## 7. 复现入口

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py scripts/v5/build_rph_p_minimal_fixtures.py                  # 重新生成冻结夹具
& $py scripts/v5/rph_p_minimal_smoke.py                           # 8/8 端到端检查
& $py scripts/v5/build_rph_p_real_dataset.py `
    --workbook '..\[3+2]dataset-20261130.xlsx'                    # 真实数据（.v5_local）
& $py scripts/v5/benchmark_rph_p_minimal.py --engine minimal `
    --fixtures-dir tests/rph_p_fixtures --out .v5_local/rph-p-minimal/benchmark_fixtures
& $py scripts/v5/benchmark_rph_p_minimal.py --engine minimal `
    --dataset .v5_local/rph-p-minimal/realdata/dataset_combined.json `
    --out .v5_local/rph-p-minimal/benchmark_combined
& $py bin/rph-p run .v5_local/rph-p-minimal/realdata/dataset_combined.json `
    --mode explain --output .v5_local/rph-p-minimal/real_batch
```

证据文件（本地、不入库）：`.v5_local/rph-p-minimal/{smoke,benchmark_fixtures,
benchmark_combined,real_batch,realdata}/`；契约夹具与黄金期望已入库
（`tests/rph_p_fixtures/`）。
