# RPH-P Minimal V1.0 多 Agent 开发与验收清单

> **交付状态（2026-12）**：Wave 0/1/2/3/5 已签收，Wave 4 L1 工程接通、L2 硝酮子集通过，
> `[4+3]` 与 L3 记录因数据/规则阻塞如实登记。证据、测试命令、基准比率与剩余缺口见
> [`RPH_P_MINIMAL_V1_DELIVERY.md`](RPH_P_MINIMAL_V1_DELIVERY.md)。

以《RPH-P Minimal V1.0 开发方案》为化学范围，以本地 RPH `main @ a09e849` 为核对基线。先交付一条可复现的硝酮 [3+2] 路径，从原料结构枚举到既有 RPH-C 计算工单。接口冻结后，反应中心、缺失恢复、耗散编译与独立验收同步推进。首期交付六个确定性工具，最后再编写供 Codex 或 DSH 使用的 Skill。

## 1. 现有实现与本次决策

| 现有实现 | 本次如何接入 |
| --- | --- |
| `bin/rph-p` 已委托 `rph_core/v5/mechanism/cli.py`，现有 `map`、`compile` 可运行；`compile_graph` 接收 `structure_candidates` 和 `approved_edits` | 在现有 V5 包下新增 `rph_core/v5/mechanism/minimal/`。沿用 `rph-p`；新增六个工具子命令与 `run`。既有 `compile` 用显式参数分流新旧输入，兼容原参数及行为 |
| `checks.py` 已有 RDKit 解析、结构身份、原子计数与电荷审计；`contracts.py` 已有稳定哈希和旧交换格式校验 | 复用基础操作。为 Minimal 增加独立的路径生成与重放审计；复用函数前以同位素、芳香表示和立体实例验证其语义 |
| 旧 `mapping.py` 从给定产物搜索映射；旧 `compile.py::_filter_row_pathways` 会过滤部分同产物竞争路径 | 新路径先按局部规则生成候选，再匹配实验产物。跨越旧编译过滤器，向 C 提供经校验的旧格式投影，并逐条核对 `path_id → pathway_id / step_id → job_key` |
| `rph_core/v5/planning/obligations.py::plan_jobs` 消费 `reaction_graph.v1`；`peb_inputs.py` 有映射号到 XYZ 索引的连接点 | 只在消费边界即时投影 `FULL_CORE_PES` 的合格路径；P 保有唯一权威 `CompletedReactionGraph`。投影属于兼容输出，生成后交回既有规划器；同产物不同路径需保留独立 TS 工单与可执行的独立进攻初猜，端点物种资产则复用 |
| `config/mechanism_templates.yaml` 旧 `[4+3]` 条目标为 `Oxidopyrylium Cycloaddition`；`data/cleaning_report.md` 的 20 条历史记录归为 `dearomatization_cycloaddition` | 单独核对 20 条历史记录是否属于目标 `oxyallyl_4_3` 及其规则子域。候选库、黄金子集和实际通过数分别统计；已有模板名称不提供活性物种或正确映射的证据 |
| 本地 `[3+2]dataset-20261130.xlsx` 的 SHA-256 与既有审计匹配。审计记录 50 条来源行，旧方案列出 19 组原始底物–产物结构对 | 用同一源文件开展来源行和化学体系核销。19 组原始端点对仍需按活性物种归一化，对重叠批次做联表。真实数据、黄金映射和逐例内测输出放 `.v5_local/`，公开仓库测试使用合成夹具 |

## 2. Wave 0 冻结契约

由集成负责人提交一个契约 PR，放入可导入类型、四份最小合成夹具（直接反应、缺失活性物种、同产物异路径、带外围耗散的完整图）和接口测试。下列接口为拟冻结签名，先确定字段与状态语义，再让各 Agent 开始依赖这些文件。

| 接口 | 输入 → 输出 | 必须写进契约的行为 |
| --- | --- | --- |
| `inspect_reaction(record, *, mode)` | 结构记录 → `InspectionReport` | 元素/同位素与总电荷差分、角色、缺失项、候选规则及证据；保留原始输入。配平只在登记的小分子集合内提出候选 |
| `transform_species(record, inspection, *, mode, rule_id=None)` | 结构记录和诊断 → `SpeciesCandidates` | 输出候选、原子来源、规则及版本、候选状态。歧义显式呈现；保留原料、活性物种、核心直接产物和最终产物之间的区别 |
| `identify_center(species_candidates, *, mode)` | 活性物种组合 → `CoreReactionGraph` | 结构规则决定候选集合；`EXPLAIN` 将已知端点关联到候选；无端点的 `PREDICT` 独立完成枚举。显式记录 `site_id/regio_id/stereo_id`、进攻约束、简并度和覆盖范围 |
| `enumerate_dissipation(core_graph, inspection, species_candidates)` | 核心图 + 相关结构线索 → `DissipationSpec` | 一阶触发；输出已确认显式边、待验证边或有效通道，保存证据状态及描述符槽位 |
| `compile_graph(core_graph, dissipation, species_candidates)` | 核心图 + 外围耗散 + 物种来源 → `CompletedReactionGraph` | 编译二分图与 `compute_spec`、`feature_spec`、`model_spec`，绑定阶段、路径 ID 和竞争集合；状态由独立审计后发布 |
| `validate_reaction(graph)` | 核心图或完整图 → `ValidationReport` | 逐路径重放和分层检查，输出错误定位与规则版本。下游只接收审计通过的对象；校验器独立于候选生成器 |

**身份与数据边界**

- [ ] `Species`、`ReactionPath`、`ReactionGraph`、`Diagnostic` 及三类规则 `CoreRule`、`TransformRule`、`DissipationRule` 一次冻结；`CompletedReactionGraph` 使用明确的 schema 名与版本。各工具的中间结果只承担该步输入输出。
- [ ] `AtomUID` 标记当前化学体系内单个原子出现，经过编辑时继承；本地 RDKit 下标、外部 map number、零基 XYZ 下标分别保存和转换。重复组分分别分配原子出现；原子编号扰动后比较化学等价的映射与路径集合，对称轨道允许等价代表，避免把原始索引写入稳定身份。
- [ ] `species_id` 表示含立体、电荷和多重度的分子身份；反应式可重复引用同一物种并明确计量。`product_id` 表示产物身份；`path_id` 还区分起始状态、局部编辑及规则允许的进攻途径。仅在保留同位素、反应角色、立体与进攻约束的对称等价被验证后归并，并记录等价类及简并度。
- [ ] 冻结 `READY / NEEDS_COMPLETION / REVIEW_REQUIRED / UNSUPPORTED / INVALID` 的进入条件。恢复歧义、关键立体未定、搜索预算耗尽或目标产物不吻合须有诊断及作用域；覆盖截断须标明 `coverage` 不完整。评审中间结果可保存，计算投影须经验证。
- [ ] 固定规则版本和内容哈希；定义 `core_graph_hash` 只依赖活性反应物和核心化学，`CompletedReactionGraph` 可带前体路线和后处理来源。`activation_mode` 用 `DIRECT / OXIDATION / CONDENSATION` 记录该输入路线并关联 `ConditionRun`；在同一活性体系中切换前体生成方式时允许损耗掩码改变，C 的本征作业键保持一致。
- [ ] 观测字段（产率、rr、dr、结果衍生产物）和实验条件单独保存在实验记录。只有带结构和证据的参与反应物种进入 P 的化学输入；`PREDICT` 拒收结果字段，与 `EXPLAIN` 共用核心枚举。`EXPLAIN` 的逆向恢复可用已知产物，并以证据记录候选选择过程；盲评输入从预测时可取得的信息拼装。
- [ ] 完整图输出按 `reaction_graph / compute_spec / feature_spec / model_spec` 声明，保存规则范围、候选及排除原因、诊断和审计引用。`validation`、时间戳、来源行和匹配说明独立于核心化学身份；规则改变时记录版本修订，计算投影保留可追溯的边和路径身份。

## 3. Agent 分工与可直接派发的任务

两位研究者分别担任**化学审核**和**集成验收**。化学审核负责规则子域、负例和黄金标签，集成验收负责接口、分支、合并与证据。四个开发 Agent 各占一个代码区域，验收 Agent 单独编写判据与回归样例。下表路径除特别标注外均相对 RPH 根目录。

| Agent / 分支 | 独占写入范围 | 可并行开工点 | 交付及可独立演示的结果 |
| --- | --- | --- | --- |
| A · 反应中心执行器 `rph-p/rcc` | `minimal/molecule.py`、`minimal/center.py`、`tests/test_rph_p_center.py` | Wave 0 固定 `CoreRule` 后，用合成硝酮规则完成纵切 | AtomUID、SMARTS 位点匹配、两种端点连接、规则约束立体枚举、映射继承、等价归并。观察产物前后候选集一致；同产物不同路径保留 |
| B · 缺失诊断与恢复 `rph-p/recovery` | `minimal/inspect.py`、`minimal/transform.py`、`minimal/rules/{activation,postprocessing}.yaml`、`tests/test_rph_p_recovery.py` | 用冻结的物种对象和夹具，先验收诊断输出 | `INVALID_STRUCTURE`、差分、缺角色、缺活性物种、疑似缺试剂、立体未定等。缩合、规定前体活化、脱保护/芳构化的受限恢复，保留原子来路及所有合规候选 |
| C · 化学规则 `rph-p/core-rules` | `minimal/rules/{nitrone_3_2,oxyallyl_4_3}.yaml`、`tests/test_rph_p_core_rules.py`；真实标签与来源登记在私有本地目录 | 与 A 同步。先用固定夹具核定规则，用实际数据核对 `[4+3]` 家族来源 | 两个家族各自的反应角色、SMARTS、局部键级/电荷变换、分子内外及允许立体组合、反例与范围。新增家族规则靠登记与夹具加载完成，核心执行器保持同一实现 |
| D · 耗散与编译 `rph-p/dissipation-graph` | `minimal/dissipation.py`、`minimal/compile.py`、`minimal/rules/dissipation.yaml`、`tests/test_rph_p_compilation.py` | 用冻结最小 CoreReactionGraph 夹具开工 | 一阶外围耗散、三种证据表达、二分图、固定三阶段方程、分母集合与掩码。按三类计算标签生成规范，每个核心竞争路径都有对应计算声明 |
| E · 独立审计与基准 `rph-p/audit` | `minimal/validate.py`、`tests/test_rph_p_validation.py`、`tests/rph_p_fixtures/`（Wave 0 夹具交付后）、`scripts/v5/benchmark_rph_p_minimal.py` | 与 A–D 同时设计正确、缺失和故障注入夹具 | 预先冻结黄金断言，逐路径重放；运行旧 Cleaner 对照和新内核，报告覆盖、错误、原因与耗时；逐例登记审计状态，研发失败案例可进入后续非盲调试集 |
| 集成负责人 `rph-p/minimal-v1` | Wave 0 的 `minimal/models.py`、`minimal/api.py` 接线、现有 CLI、`minimal/compat.py`、集成测试及 Wave 5 `SKILL.md` | 先合并契约；随后可用夹具打通 CLI、C 投影与工单 | 保证各 Agent 不会同时改公共文件；合并时跑真实导入和回归。集成负责人对接 F/M，使用仓库 `rph-t` 作为当前 M/T 下游边界 |

`minimal/` 表中各路径位于 `rph_core/v5/mechanism/minimal/`。Agent C 是并行开发角色，`RPH-C` 是下游量化计算模块。

### 分支协作

先在 `rph-p/minimal-v1` 合并 Wave 0，给所有开发 Agent 同一个契约提交 SHA。下列 PowerShell 命令由集成负责人从 RPH 根目录执行一次，分别创建独立工作树。验收门按当前集成分支核对，开发 PR 可在前置门通过前先送审。

```powershell
$rphContractSha = '<Wave 0 契约提交的 SHA>'
$rphTasks = 'rcc', 'recovery', 'core-rules', 'dissipation-graph', 'audit'
foreach ($rphTask in $rphTasks) {
    git worktree add -b "rph-p/$rphTask" "../_scratch/rph-p-$rphTask" $rphContractSha
    if ($LASTEXITCODE -ne 0) { throw "Unable to create worktree for $rphTask" }
}
```

合并顺序为契约 → 硝酮规则和执行器 → 直接反应独立审计 → 恢复与耗散编译 → 批处理验收 → Skill。规则加载与执行器如果相互依赖，先合并固定契约夹具再在集成分支接线。所有工作树共用经验证的 Python 环境，各自使用独立的测试临时目录和输出目录。

### 给各 Agent 的派发模板

> 从集成负责人公布的契约提交分出独立分支或 worktree。读取本文第 2 节、对应分工行及 Wave 验收清单。第一笔提交覆盖本工单的最小可测行为，随后实现剩余条目。只修改分工路径，确需调整公共字段时向集成负责人提交输入、预期输出与兼容影响。提交时附基线 SHA、自己写入的文件、运行命令和结果、已验证范围、剩余失败及复现夹具。真实数据证据在 `.v5_local/` 留存，合成复现用于可共享的 PR。

- **派给 A**：先做预制硝酮直接环加成，交付“枚举全部候选 → 关联来源端点 → 输出可重放编辑”。加入原子/组分重排、多位点、分子内和同产物异途径，再与 C 对接第二家族。
- **派给 B**：先让一个前体净反应返回准确缺口，再经硝酮缩合恢复交给 A。对氧化及后处理录入明确前提，负例保留诊断与恢复候选，原始净反应与已配平核心边分别核销。
- **派给 C**：先提交硝酮核心规则和首批黄金答案，再核验当前来源是否确有目标氧烯丙基 [4+3] 子域，登记代表性的直接反应、规定前体和反例。和 A 统一进攻与立体约束，和 B 统一活性物种形态。
- **派给 D**：先将合成核心图编译为 P/C/F/M 输入，再加入六类耗散标签、三种表达方式和阶段共享参数。用同产物异进攻及为不同反应物参考态构造两条回归路径。
- **派给 E**：先独立编写黄金期望和五类故障注入，再连接实现。负责出具 Wave 验收报告，区分已支持、存在缺口、超出规则，以及分母中尚无黄金答案的记录。

## 4. 合并顺序与逐步验收

Wave 编号表示验收先后。开发期间 B/D/E 可用 Wave 0 夹具先完成各自核心功能，A/C 一起攻第一条硝酮纵切。Wave 1 通过后即可开始代表体系的 C 规划；Wave 2、3 的集成验收可独立推进，Wave 4 正式批处理使用两者合并后的版本。

### Wave 0 · 契约与基线

- [ ] 集成负责人合并公共契约与合成夹具；A–E 均可在独立工作树载入同一输入并解析预期输出。记录依赖版本、规则版本和验收命令，接口改动集中进一笔契约修订。
- [ ] 化学审核者登记 19 组硝酮和候选 20 条 [4+3] 的来源、去重键、反应家族、规则子域和可审状态，为已入黄金集合的记录确认活性物种、核心新键、允许路径及立体约束。先锁定分母和分类，再运行新程序。
- [ ] E 冻结旧 Cleaner 的输入版本、映射/报错/耗时输出。旧入口不可执行时登记原因，使用可追溯的历史报告作参考，将缺少可比运行的指标标为不可比；真实数据只在 `.v5_local/` 写入。
- [ ] 集成负责人运行 V5 基线和 V4 兼容检查，将已存在的测试或环境问题随基线登记。

### Wave 1 · 直接硝酮最短闭环

- [ ] 合并 A 和 C 的硝酮规则，再合并 E 的核心审计；先通过一个预制硝酮直接环加成，输出活性反应物到直接产物的守恒映射和成键变化。
- [ ] 同一直接反应的 `PREDICT` 与 `EXPLAIN` 给出相同核心候选集合；后者可标出实验匹配。多位点和两种区域连接均纳入；立体路径只展开化学规则允许的组合。遇到可反应位点但未支持的立体自由度，明确覆盖缺口。
- [ ] 独立负例覆盖元素/同位素或电荷破坏、映射非双射、旁观骨架改动、旁观立体翻转、少枚举一个合法路径。重放比较结构、电荷和已定义的立体；对称、原子编号和组分重排用等价类检查。五类负例均被阻断，黄金样例错误接受数为零。
- [ ] 最少一条真实直接反应通过人审与投影，由 `RPH-C` 生成含路径和反应中心的有效计划。用两个不同 `path_id` 通往同一产物的合成例测试 TS 工单，检查作业去重和构象起点是否保持路径区分；代表体系可以据此提前启动实算。

### Wave 2 · 诊断、恢复与第二家族

- [ ] B 用净反应测试 `inspect → transform → identify → validate`。直接、硝酮缩合、已登记氧化前体及限定的脱保护/芳构化均有正负例；保留核心直接产物、最终产物和原子来源。缺少参与原子时显示诊断和证据缺口。
- [ ] 对多个相容候选、未知前体、无法反演的后处理和关键立体缺失分别保留原因和候选；测试覆盖零候选、多候选及唯一经验证候选。`PREDICT` 的变换仅使用预测时可知结构，结果字段注入后输入被拒绝。
- [ ] `oxyallyl_4_3` 在同一 RCC 执行器上通过合成对照、可追溯真实代表及家族反例；全量历史案例可分流为已确认、待核实或超范围。目标家族缺少可核实的真实代表时，记录数据阻塞，硝酮链路继续。

### Wave 3 · 耗散与完整反应图

- [ ] D 按 Stage 1 `GENERATION_LOSS/PRECURSOR_DEGRADATION`，Stage 2 `ACTIVE_SPECIES_LOSS/NON_CORE_COMPETITION`，Stage 3 `PRODUCT_DEGRADATION/REVERSE_PROCESS` 枚举一阶外围通道；触发器对应结构和规则版本。`EXPLICIT_EDGE` 有结构证据且通过守恒；`HYPOTHETICAL_EDGE` 带待验证证据；`EFFECTIVE_CHANNEL` 只记录损耗及槽位。核心环加成的区域、立体和位点副产物继续按核心路径验收。
- [ ] 完整图有物种、反应节点、方向和计量；全图引用闭合、显式边可重放。`FULL_CORE_PES` 只发给合格核心路径；外围描述符用 `DESCRIPTOR_ONLY`，无需新量化任务的通道用 `NO_COMPUTE`。覆盖缺口和未知过程进入诊断与后续 OOF 残差研究。
- [ ] `model_spec` 输出冻结的 `Y_base = P_target × exp[-(L1+L2+L3)]`，`Ls = ms × softplus(bs + wsᵀzs)`。`P_target` 聚合同一反应物参考态、符合平行竞争近似的路径权重 `gᵢ × exp(-βΔGᵢ‡)`，显式携带简并度、目标及分母集合。温标和能垒口径作为下游求值协议；不满足竞争假设的集合给出诊断并保留独立分组。同一损失只有一个计数归属；直接使用活性物种关闭生成损失掩码；仅有最终产率时允许合并拟合阶段损失的参数。
- [ ] 改动实验温度、溶剂、产率、rr/dr，核心身份及工单键保持一致。突变试验覆盖假设边误当观察结果、重复扣损、不同参考态误放同一分母、未验证路径进入 C、两条异进攻路径误合并。

### Wave 4 · 真实数据验收

| 层级 | 输入与运行 | 通过证据 |
| --- | --- | --- |
| L1 · 3–5 个代表体系 | 尽量覆盖 S01 预制硝酮、S02 原位缩合、S03 RR/DR 竞争、S04 多位点、S05 已核实氧烯丙基 [4+3] 活化；同一体系可覆盖多个点 | 每个入选体系产生完整图与有效 C 工单。至少选一组计算量可控的核心竞争体系做真实计算，保存可比较参考、目标虚频振型、双向 IRC 端点匹配、计算日志和资产哈希。全部 dry-run 只能签收工程接通 |
| L2 · 目标 39 个结构基准 | 19 组硝酮与候选 20 条 [4+3] 按 Wave 0 核定的数据分母独立运行；方法在真值盲评前冻结 | 零错误映射接受、零 READY 核心不守恒、零未授权骨架改变、零已声明搜索范围内漏枚举、零静默失败、零运行时 Agent 调用。报告每族覆盖及正确率、预登记支持子集和每例拒绝原因。常规映射 P95 50 ms 为优化目标，记录硬件、版本、预热、样本范围及失败耗时统计 |
| L3 · 硝酮来源行与模型 | 现有审计 50 条来源行都进入台账，建立 `source_row_id → system_id → path_id/product_id → observation_id` 的可追溯关联 | 同化学图多条件复用；未指派观测须有原因。R0 简单基线 → R1 核心本征 → R2 加已知耗散 → R3 加条件及残差，在相同分组切分与可比观测集合报告 MAE、RMSE、OOF R²、可核定 rr/dr 误差及残差分布。残差标签由折外基础预测产生，测试折的结构图只用预测时可知输入。指标不可估计时记录原因与样本数 |

基准日志每例包含来源 ID、家族、预先标注适用性、预期与实得路径数、匹配强度、错误码、耗时、规则和输入版本。报告同时展示 `READY/输入总数`、`正确 READY/已有人审的 READY`、`正确 READY/已核实为规则内的总数` 和 `正确枚举的黄金路径/该范围内预先登记的黄金路径`。按家族分组输出，每项给出分母和未核实数。L3 的受限样本用于流程可行性及方向判断。

### Wave 5 · Skill 与旧入口切换验收

- [ ] Skill 覆盖正常直接环加成、可恢复缺口、超出规则的异常各一例。按照 `inspect → transform（需要时）→ identify → dissipation → compile → validate` 输出证据；对未解决项保留 `unresolved.jsonl`，新规则走人工批准和测试。
- [ ] 批量入口继续处理有坏记录的数据集，并可重跑得到一致核心图和工单键。批量产物至少含 `inspection.json`、`core_graph.json`、`reaction_graph.json`、`validation.json`、`unresolved.jsonl`、`benchmark_report.json`；计算/特征/模型文件可从唯一权威图导出。
- [ ] 核心化学基准、使用方兼容测试和回切演练通过后，将新流水线默认切换到 Minimal；旧 Cleaner 对照与既有 CLI 兼容入口随版本保留。对短期后端差异记录触发条件和回切方式。

## 5. 交付命令与合并回执

本次基线预检使用仓库 `.venv` 和工作区内独立 pytest 临时目录。V5 相关 102 项测试通过，V4 兼容 40 项测试通过，导入检查通过。V4 测试出现一条既有的 Pydantic 弃用提示。上述结果覆盖当前代码，Minimal 工具的数据基准及实算证据由对应 Wave 交付。

现有 Windows 基线命令，从仓库根目录执行。每次使用新的 pytest 临时目录。

```powershell
$rphPy = '.\.venv\Scripts\python.exe'
$rphTestTmp = Join-Path (Get-Location) ('.v5_local\pytest-rphp-' + [Guid]::NewGuid().ToString('N'))
& $rphPy -m pytest -q --basetemp $rphTestTmp tests/test_v5_contracts.py tests/test_v5_mapping.py tests/test_v5_mechanism.py tests/test_v5_planning.py tests/test_v5_m0_integration.py
& $rphPy -m pytest -q --basetemp ($rphTestTmp + '-v4') tests/test_v4_protocol_contract.py tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
& $rphPy scripts/ci/check_imports.py rph_core
```

以下命令是 Minimal 待实现的 Windows CLI 验收样式。六个子命令分别对应六个工具；`run` 只负责批处理串联。`compile` 的 `--minimal` 是兼容分流建议，由 Wave 0 定稿；输入文件路径也随夹具合同冻结。

```powershell
& $rphPy bin/rph-p inspect fixture.json --mode predict
& $rphPy bin/rph-p transform fixture.json --mode explain --rule nitrone_condensation
& $rphPy bin/rph-p identify species_candidates.json --mode predict
& $rphPy bin/rph-p dissipation dissipation_input.json
& $rphPy bin/rph-p compile --minimal compile_input.json
& $rphPy bin/rph-p validate reaction_graph.json
& $rphPy bin/rph-p run dataset.json --mode explain --output .v5_local/rph-p-minimal/results
```

每次集成签收应留下 **契约 SHA、规则版本、可复现命令、测试结果、代表化学证据、下一 Wave 可接收的文件**。核心零容忍指标由独立审计人签收，规则适用性由化学审核人确认。设置两次明确交付点：Wave 3 签收确定性内核，Wave 4 签收真实科研闭环；完成 Wave 5 后再发布带 Skill 的版本。

### 依据

- 用户提供的 [RPH-P Minimal V1.0 开发方案原文](https://chatgpt.com/library?file_id=libfile_877d24ea5520819180097bb52c4c8d2b&account_id=personal)
- 仓库 [V5 实现契约](V5_STAGE1_IMPLEMENTATION_CONTRACT.md)、[RPH-P V5.2 开发方案](RPH_P_V5.2_DEVELOPMENT_PLAN.md) 与 [V5 仓库约定](../AGENTS.md)
