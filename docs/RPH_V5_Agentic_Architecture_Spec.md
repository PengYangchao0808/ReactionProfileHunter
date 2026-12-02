# RPH V5 Agentic Architecture Spec
## 五模块自主物理有机化学研究系统：Agent 部分开发总纲

**文档性质**：架构设计规范与开发总纲，不是实现报告  
**版本**：v0.1（2026-12-02）  
**适用范围**：RPH V5 Stage 1 之后的 Agent 化扩展  
**上位文档**：[RPH 后续研究工作大纲](RPH_POST_STAGE1_RESEARCH_ROADMAP.md)（科学问题、WP0–WP10、M0–M6）  
**现状基线**：[V5 实现契约](V5_STAGE1_IMPLEMENTATION_CONTRACT.md)、[V5 实现报告](V5_STAGE1_IMPLEMENTATION_REPORT.md)

> 本文把“RPH-E / RPH-P / RPH-C / RPH-F / RPH-M + Deterministic Orchestrator”的架构讨论冻结为可开发、可验收的规范。文中标注 **[现状]** 的内容已对照当前仓库核实；标注 **[拟议]** 的内容是设计决策，尚未实现；标注 **[待决]** 的内容是必须在 Wave 0 裁决的既有冲突。所有数值阈值均为初始策略，需用首批真实数据校准。

---

## 0. 与既有工作的关系

### 0.1 本文与路线图的分工

| 维度 | 路线图（ROADMAP） | 本规范（SPEC） |
|---|---|---|
| 回答的问题 | 研究什么、为什么、按什么顺序验证 | 系统如何组织、模块如何解耦、如何调度与审计 |
| 单位 | 工作包 WP0–WP10、里程碑 M0–M6 | 模块 E/P/C/F/M、Orchestrator、Blackboard、契约、Wave |
| 成功标准 | 科学假设 H1–H6、可辨识性、Phorbol 前瞻验证 | 六条铁律、Gate G0–G5、状态机、复现层级、Benchmark B1–B3 |

两份文档共用同一套科学原则。冲突时：**科学口径以路线图为准，架构与契约以本规范为准。**

### 0.2 模块命名迁移 [现状 → 拟议]

当前 V5 是 P/C/F/T 四线。本规范采用五模块，映射如下：

| 当前 [现状] | 本规范 [拟议] | 迁移说明 |
|---|---|---|
| `rph_ml/workbook.py`、`observations.py`、`audit.py`、ChemEx 插件 | **RPH-E** | 从 T 中拆出“实验观测构建”，并与 ChemEx 文献挖掘合并 |
| `rph_core/v5/mechanism/`、`rph-p` | **RPH-P** | 保留；新增 P4 Equation Compiler、P5 Hypothesis Manager、Gate G4–G5 |
| `rph_core/v5/planning/`、`rph-c` | **RPH-C** | 保留；新增 DiscoveryEvent、失败三分类、全局去重缓存键 |
| `rph_features/`、`rph-f` | **RPH-F** | 保留；新增 Registry、Constructor、Reducer、Discovery、FoldFeatureView |
| `rph_ml/baselines.py`、`selectivity.py`、`folds.py`、`oof.py`、`ablation.py` | **RPH-M** | 保留 B0–B3；新增可微物理算符、Closure Registry、Identifiability、Attribution、Triage |
| `rph_core/v5/planning/store.py::JobStore` | **Blackboard（计算子集）** | 现有 WAL 台账是 Blackboard 的 `calc_tasks` 前身，需扩展而非替换 |

**禁止**在迁移期间同时维护 T 与 E/M 两套标签口径。切换以 `observations.v1` → `VerifiedReactionRecord + ObservationSet` 的只读适配器完成，旧资产保留可读。

### 0.3 已核实的现状 [现状]

- `JobStore` 已使用 SQLite WAL、`job_key` 主键幂等、单写者租约、`job_attempts` 审计，但只管理计算工单。
- `qc_asset.v1` 已有资产级 `synthetic: bool`；`features.v1` 有 `synthetic_assets` 计数；`run_manifest.v1` 有 `dry_run` 标志。**尚未**有三值 `execution_mode`，也**尚未**在训练入口拒绝合成资产。
- `reaction_graph.v1` 的 `content_hash` 已排除 provenance/review/source/labels。
- `config/defaults.yaml` 的 `v5:` 段为 L4–L1 全部作业配置了 `solvent: acetone`、`solvent_model: CPCM`（xTB 作业为 ALPB），同时 `planning.reference_phase: gas`。**见 §12 D-1。**

---

## 1. 总体定位与架构平面

### 1.1 系统定位

RPH 是**以反应知识黑板为中枢、以物理方程编译为核心、以可微机器学习为求解器、以残差驱动机理发现为反馈机制**的自主物理有机化学科研系统。

Agent 负责传统确定性程序难以处理的部分：化学语义理解、机理假设生成、异常诊断与科研决策建议。反应动力学、量子化学、特征计算与模型训练由确定性科学程序执行。

### 1.2 六条全局架构铁律

| 编号 | 铁律 | 强制约束 | 程序化验收方式 |
|---|---|---|---|
| I | Blackboard Only | 五模块间只通过黑板流转版本化科学对象；无直接调用、自由对话或共享可变内存 | 导入图测试：`rph_e/rph_p/rph_c/rph_f/rph_m` 两两之间不存在 import；事件路由全部经 Orchestrator |
| II | Physics First | 物理结构由 RPH-P 编译；RPH-M 只能在 `allowed_models` 与 `feature_slots` 内求解，不得修改算子拓扑 | M0 Compiler 拒绝未在 Equation IR 中声明的 channel/slot；训练前契约断言 |
| III | Evidence Before Explanation | 候选机理须经计算或实验验证才能升级为解释 | 机理晋升 H0–H4 状态机；`MECHANISM_VALIDATED` 要求 H4 证据引用 |
| IV | Immutable Revisions | 所有科学对象不可变；回溯创建新版本，不覆盖历史 | Repository 只允许 insert；`superseded` 为状态而非删除；历史 `graph_revision` 永久可读 |
| V | Identifiability Before Attribution | 未辨识的微观参数不得被解释为确定机理 | 每条归因携带解释等级；`PARAMETER_IDENTIFIED` 以上必须有 IdentifiabilityReport 引用 |
| VI | Deterministic Control | Agent 只能返回类型化行动建议；调度、回溯、升级、停止全部由确定性函数决定 | `reduce_event/plan_tasks/stable_priority_sort` 无 LLM 调用；REPLAY 模式端到端无网络 |

### 1.3 五个架构平面

| 平面 | 模块 | 核心任务 | 不得越权 |
|---|---|---|---|
| 科学事实层 | RPH-E | 确定实验实际观察到了什么 | 不得修改科学理论；不得补全未报告的数值 |
| 科学理论层 | RPH-P | 定义有哪些物理过程及如何组织 | 不得伪造计算证据；不得读取 PREDICTIVE 模式下的标签 |
| 科学证据层 | RPH-C、RPH-F | 计算并组织微观物理信息 | C 不得改变机理拓扑；F 不得重定义物理模型或掩码 |
| 科学求解层 | RPH-M | 学习未知物理函数并诊断理论缺口 | 不得放松物理约束换取更低训练误差 |
| 科研控制层 | Orchestrator | 确定何时执行、回溯、升级和停止 | 不得自行解释化学；不得调用 LLM |

---

## 2. 模块内部统一结构

每个模块均为“确定性科学内核 + 受控 Agent 钩子”双层：

```text
┌──────────────────────────────────────────────┐
│ Module (rph_x)                               │
│  ┌────────────────────────────────────────┐  │
│  │ Scientific Kernel (确定性)              │  │
│  │  执行 · 计算 · 验证 · 契约校验           │  │
│  └────────────────────────────────────────┘  │
│  ┌────────────────────────────────────────┐  │
│  │ Agent Hook (受控)                       │  │
│  │  理解 · 假设 · 诊断 · 行动建议           │  │
│  │  输入规范化 → 决策哈希 → 缓存/调用       │  │
│  └────────────────────────────────────────┘  │
└──────────────────────────────────────────────┘
```

**Agent 钩子约束**：

1. 只能返回类型化 `ActionProposal`，禁止返回 Shell、SQL、Python 或跨模块 API 调用。
2. 决策哈希 \(H_{\mathrm{decision}} = H(I, P, M, S, C)\)：规范化输入、提示词/规则版本、模型身份、输出 Schema、可选行动集合与运行配置。
3. 缓存命中即重放，不调用模型。`T=0` 是必要非充分条件，不单独承诺确定性。
4. 钩子不持有任何可变状态；所有输出写入黑板前必须通过 Schema 校验。

```json
{
  "action": "PROPOSE_STEPWISE_PATH",
  "target_revision": "graph_v1",
  "evidence_refs": ["calc_artifact_21"],
  "reason_code": "IRC_ENDPOINT_MISMATCH",
  "confidence": "CANDIDATE",
  "requested_capability": "TS_SEARCH",
  "decision_hash": "sha256:..."
}
```

---

## 3. RPH-E：实验证据构建（Extraction）

### 3.1 科学目标

不是抽取 SMILES 和产率，而是建立**可用于动力学辨识的实验观测体系**。

### 3.2 五段流水线

| 段 | 职责 | 确定性/钩子 |
|---|---|---|
| E0 Retrieval | 主题检索、文献去重、正文与 SI 匹配 | 钩子辅助检索词；去重为确定性 |
| E1 Extraction | 结构、条件、产率、选择性、操作过程提取 | 钩子做语境消歧；抽取模板确定性 |
| E2 Normalization | 原子映射候选、单位归一化、立体化学、试剂角色 | 确定性（RDKit） |
| E3 Validation | Linter、证据定位、矛盾检测 | 确定性 |
| E4 Verification | ChemEx 人工审核、记录版本锁定 | 人工 |

### 3.3 四类数据与八种报告状态

四类：`Reaction Identity`、`Experimental Conditions`、`Observations`、`Evidence`。

| 状态 | 含义 | 对建模的影响 |
|---|---|---|
| `REPORTED` | 文献明确报告 | 可作监督 |
| `DERIVED` | 可由明确数据确定性推导 | 可作监督，保留推导链 |
| `NOT_REPORTED` | 文献未报告 | 缺失；**不得**补默认值 |
| `AMBIGUOUS` | 原文歧义 | 缺失；进入人工审核 |
| `BELOW_LOD` | 低于检测限 | 删失/区间观测 |
| `INTERVAL_CENSORED` | 仅报告区间或上下限 | 删失/区间观测 |
| `NOT_APPLICABLE` | 对当前反应不适用 | 结构性缺失 |
| `CONFLICTING` | 证据相互矛盾 | 阻塞下游，进入 Loop 1 |

**三条硬规则**：未报告副产物 ≠ 无副反应；未报告 dr ≠ 单一非对映体；未报告滴加时间 ≠ 任何默认值。

### 3.4 OperationProtocol [拟议]

加料方式决定瞬时偶极体浓度 \(J_D(t)\)，进而决定二聚竞争，必须作为一等对象：

```yaml
operation_protocol:
  reactor_mode: BATCH            # BATCH | FLOW | CSTR
  feed_mode: DROPWISE            # ONE_POT | DROPWISE | PORTIONWISE | CONTINUOUS
  feed_duration: {value: null, status: NOT_REPORTED}
  temperature_profile:
    - {temperature_K: 298.15, duration_s: null}
  initial_concentration: {value: 0.05, unit: mol/L, status: REPORTED}
  addition_order: null           # NOT_REPORTED 时保持 null
```

### 3.5 分级审核而非全阻塞

| 状态 | 条件 | 允许进入 |
|---|---|---|
| `VERIFIED_CORE` | 反应身份 + 核心观测已审核 | RPH-P 建图、RPH-C 本征计算 |
| `VERIFIED_FULL` | 必要条件 + 操作协议满足建模任务要求 | RPH-M 依赖浓度/时间的动力学辨识 |

文献无浓度不应阻塞本征计算；只阻止该记录参与 M-D 类参数辨识。

### 3.6 输出契约

`VerifiedReactionRecord`、`ObservationSet`、`OperationProtocol`、`EvidenceBundle`、`VerificationReport`。

**红线**：禁止未经复核推送含歧义手性或残缺条件的记录；禁止虚构或平滑产率与 RSM%。

---

## 4. RPH-P：反应图编译器与物理方程编译器（Preparation）

> **V5.2 修订**：RPH-P 的默认枚举范围、Pathway 定义、状态机与数学约定已由 [RPH-P V5.2 开发方案](RPH_P_V5.2_DEVELOPMENT_PLAN.md) 进一步冻结（ADR-025–027、ADR-P-01–21）。本章保留通用编译器职责；冲突处以 V5.2 方案为准。

### 4.1 科学目标

RPH-P 是整个系统最重要的理论模块，承担类编译器职责：

\[
\text{Chemical Hypothesis} \longrightarrow \text{ReactionGraphIR} \longrightarrow \text{KineticEquationIR} \longrightarrow \text{DissipationEquationSpec}
\]

### 4.2 六个子模块

| 子模块 | 职责 | 现状 |
|---|---|---|
| P0 Parser | 反应身份解析、原子映射、前体识别 | [现状] `compile.py`、`checks.py` |
| P1 Enumerator | RR/DR/ER 竞争路径与副反应模板枚举 | [拟议] 扩展 `templates.py` |
| P2 Graph Builder | 物种–基元反应二分图 | [现状] `models.py` |
| P3 Chemical Validator | 价态、计量、立体、对称、可达性 | [现状] 部分；[拟议] G1–G2 |
| P4 Equation Compiler | 从反应图编译动力学及耗散方程 | [拟议] 全新 |
| P5 Hypothesis Manager | 新增机理、替代路径、图版本升级 | [拟议] 全新 |

### 4.3 三阶段是化学语义标签，不是强制动力学拓扑

| Stage | 化学内容 |
|---|---|
| Stage 1 | 活性偶极体生成：前体转化、氧化、去质子化、竞争消耗 |
| Stage 2 | [3+2] 核心竞争：RR / DR / ER、二聚、重排、分步 |
| Stage 3 | 产物后演化：降解、异构化、逆环加成、差向异构化 |

真实网络允许跨阶段竞争、同时发生及可逆过程。**RPH-P 的基本对象是完整反应网络；三阶段耗散表达式是该网络在特定条件下的约化结果（见 §8）。**

### 4.4 六道 Gate

| Gate | 审计内容 | 验收条件 |
|---|---|---|
| G0 | 化学合法性 | 元素、价态、电荷、原子映射、计量一致 |
| G1 | 几何可达性 | 成键几何、环尺寸、构象合理性 |
| G2 | 对称性与宇称 | 去重，保留真实立体差异与简并度 |
| G3 | 反应覆盖度 | 已知产物可由候选图解释（**仅 EXPLANATORY 模式**） |
| G4 | 物理方程合法性 | 反应级数、单位、守恒、边界、约化条件一致 |
| G5 | 预测任务合法性 | 图中不存在来自待预测实验结果的信息泄漏 |

**G5 与两种工作模式**：

| 模式 | 允许读取 | 输出去向 |
|---|---|---|
| `PREDICTIVE` | 底物、候选目标、实验条件 | 预测 Benchmark、 sealed test |
| `EXPLANATORY` | 真实产率、选择性、产物 | 事后解释、残差驱动假设拓展 |

两种模式共用代码，但输出的数据集与 Benchmark **必须完全分离**。G3 使用实验产物做覆盖检查时，只在 EXPLANATORY 下运行；PREDICTIVE 模式下 G3 改为“候选产物空间完备性”检查。

### 4.5 软剪枝而非化学否定

G1/G2 排除的路径必须保留记录并可恢复：

```yaml
pathway_status: PRUNED
reason_code: GEOMETRIC_SCREENING
screening_level: G1
evidence_hash: "sha256:..."
reversible_pruning: true
```

几何判断可能漏掉经构象变化、分步机制或特殊电子结构实现的路径。被剪枝路径在残差触发时可被 Loop 3 重新激活。

**红线**：禁止提交量子化学计算；禁止统计参数拟合；输出的方程与图拓扑必须 1 对 1 可溯源。

---

## 5. RPH-C：本征物理证据生成与计算自愈（Computation）

### 5.1 不变原则

只负责本征物理计算；不负责实验条件解释、统计建模或机理拓扑最终裁决。

### 5.2 多保真等级是能力等级，不是强制串行

| 等级 | 计算任务 [现状 config] | 用途 |
|---|---|---|
| L4 | CREST/GFN2-xTB 构象 + r²SCAN-3c SP | 基态描述符、构象、低成本筛选 |
| L3 | ORCA XTB2 OptTS + NumFreq；r²SCAN-3c EnGrad/SP | 快速路径、近似能垒 |
| L2 | r²SCAN-3c Opt/OptTS/Freq + 双向 IRC + wB97X-3c bridge | 标准机理、驻点与热力学 |
| L1 | wB97X-D4/def2-SVP 精修 + RI-revDSD-PBEP86-D4/2021 SP | 锚点、多保真监督 |

等级选择由 Orchestrator 依科学任务与预算仲裁。候选副反应可止于 L3/L4；关键 dr 竞争路径须达 L2/L1。

### 5.3 计算资产语义与去重键

**同一分子图 ≠ 同一三维构象 ≠ 同一电子态 ≠ 同一理论等级的计算。** 全局缓存键必须包含：

| 维度 | 内容 |
|---|---|
| Species identity | 分子图、立体化学、电荷、自旋 |
| Geometry identity | 原子顺序、三维坐标、构象身份 |
| Electronic state | 波函数类型、电子态 |
| Method identity | 软件版本、泛函、基组、数值参数、**溶剂/参考相** |
| Task identity | OPT / TS / IRC / Freq / SP |
| Provenance | 输入、原始输出、解析程序版本 |

**物种去重**（`identity_hash`）与**计算任务去重**（`job_key`）是两个独立键。[现状] 已分别存在；[拟议] 把 `reference_phase` 与 `solvent_model` 纳入 `job_key`。

### 5.4 失败三分类

| 分类 | 典型事件 | 处理 | 消耗预算 |
|---|---|---|---|
| Numerical failure | SCF 不收敛、OPT 超步数 | 确定性重试 | `numerical_retry` |
| Strategy failure | 虚频错位、初猜不佳、IRC 不稳定 | Agent 钩子建议策略 | `strategy_retry` |
| Scientific discovery | 新中间体、不同产物、分步路径 | 提交 `DiscoveryEvent` → Loop 2 | `scientific_revision` |

协同 TS 搜索得到不同中间体时，**不得直接认定原反应为分步机理**。C 记录势能面行为；P 根据新驻点与 IRC 连接证据重建候选机理。

### 5.5 气相本征与条件相关机理

若 RPH-M 发现 Lewis 酸配位可能改变机理：

1. RPH-M 提出环境耦合/机理切换假设；
2. RPH-P 将配位复合物定义为新物种并构建独立机理图；
3. Orchestrator 决定是否批准新增研究范围；
4. RPH-C 对新定义物种执行标准本征计算。

RPH-C 始终不读取或拟合实验条件。显式溶剂化等环境计算须建立独立授权的 `profile_id`，不混入默认数据集。

**红线**：禁止篡改目标产物拓扑；禁止静默丢弃跑偏 IRC；禁止突破核数与内存水位线。

---

## 6. RPH-F：物理特征编译、降维与知识挖掘（Features）

### 6.1 两层职责

第一层：确定性物理特征计算。第二层：候选物理构效关系发现。

### 6.2 六个子模块

| 子模块 | 职责 | 现状 |
|---|---|---|
| F0 Registry | 特征定义、量纲、适用范围 | [拟议] 扩展 `specs.py` |
| F1 Extractor | 从量化资产提取原始特征 | [现状] `extract.py`、`charge.py`、`paths.py` |
| F2 Constructor | 系综、竞争、无量纲组合特征 | [现状] 部分 `pairs.py`；[拟议] 扩展 |
| F3 Assembler | 按方程槽位装配张量 | [拟议] |
| F4 Reducer | 共线性、降维、信息冗余 | [拟议] |
| F5 Discovery | 基于残差提出新特征 | [拟议] |

### 6.3 PhysicalFeatureRegistry [拟议]

```yaml
feature_id: TS_BOND_ASYNCHRONICITY_V1
scope: PATHWAY                      # SPECIES | CONFORMER | PATHWAY | ENVIRONMENT | NETWORK
definition: ABS(D_BOND_1 - D_BOND_2)
unit: angstrom
minimum_fidelity: L3
required_assets: [VERIFIED_TS_GEOMETRY]
symmetry: {bond_exchange_invariant: true}
missing_policy: MASKED
eligible_roles: [CYCLOADDITION_BARRIER_CORRECTION, SOLVENT_RESPONSE]
```

每个特征必须声明：归属层级、单位与坐标不变性、最低计算等级、可进入的闭合函数、缺失处理。

### 6.4 三层特征与独立环境库

| 层 | 内容 | 对应描述符 |
|---|---|---|
| Layer A 电子结构 | FMO、局部电荷、Fukui、Wiberg、氧化还原性质 | D1–D2 |
| Layer B 构象与空间 | 构象布居、预组织、Sterimol、埋藏体积、成键距离 | D3 |
| Layer C 反应路径 | TS 几何、异步性、虚频、能垒、反应热、ASM/EDA | D4–D5 |
| 独立环境库 | Kamlet–Taft、DN/AN、ΔpKa、氧化电位、浓度、操作协议 | 仅经物理通道允许时进入 |

ASM/EDA 等高成本描述符为按需补充计算，**不默认对全表执行**。

### 6.5 特征发现三步与掩码隔离

\[
\text{候选特征} \rightarrow \text{物理定义及量纲审核} \rightarrow \text{独立验证}
\]

RPH-F 可提出 `FeatureProposal`（如 \(\Delta\Delta G^\ddagger\)、\(\Delta\Delta E_{\mathrm{dist}}^\ddagger\)、\(\Delta\Delta E_{\mathrm{int}}^\ddagger\)、\(\chi_{\mathrm{dimer}}\)），但**不得自行改变 RPH-P 编译的特征掩码**。新特征经 Orchestrator 路由至 RPH-P，方程契约升级后方可进入正式训练。

### 6.6 降维限定在训练折内

VIF、相关性筛选、PCA、标准化、符号回归、理论等级选择，凡利用数据集统计信息者，必须限定在训练折内：

| 对象 | 性质 | 可否跨模型缓存 |
|---|---|---|
| `PhysicalFeatureTensor` | 原始、确定性 | 可 |
| `FoldFeatureView` | 训练折内降维/缩放/筛选后的视图 | 不可跨折复用 |

**红线**：禁止注入无物理归属的高维指纹或试剂 One-Hot 作为正式模型特征；禁止擅自更改方程通道结构。

---

## 7. RPH-M：可微物理模型求解与反向科学诊断（Modelling）

### 7.1 定位

**模型无关的可微物理闭合函数求解器**。固定物理结构，不固定函数逼近算法。

### 7.2 七个子模块

| 子模块 | 职责 | 现状 |
|---|---|---|
| M0 Compiler Runtime | 读取 Equation IR，构造可微计算图 | [拟议] |
| M1 Closure Registry | 注册可学习函数及参数约束 | [拟议] |
| M2 Trainer | 分阶段训练与端到端反向传播 | [拟议] |
| M3 Benchmark | 数据划分、模型比较、精度与物理消融 | [现状] `ablation.py`、`folds.py`；[拟议] 扩展 |
| M4 Identifiability | 可辨识性、敏感性、不确定性 | [拟议] |
| M5 Attribution | 通量、损耗、控制系数、反事实 | [拟议] |
| M6 Residual Triage | 异常模式识别，生成反向工单 | [拟议] |

### 7.3 固定物理结构，可替换闭合函数

\[
\xi_m=\log\frac{k_m^{\mathrm{loss}}}{k_m^{\mathrm{prod}}}=f_\theta(\mathbf x_m,\mathbf z_m),\qquad
\mathcal L_m=\operatorname{softplus}(\xi_m)=\log(1+e^{\xi_m}),\qquad
Y_m=e^{-\mathcal L_m}=\frac{k^{\mathrm{prod}}}{k^{\mathrm{prod}}+k^{\mathrm{loss}}}
\]

**softplus 闭合的适用边界**：仅对一级/准一级不可逆恒速竞争成立（§8.3）。二聚等二级过程不能写成常数 \(\xi_m\)，须经 K2/K3 求解；同一中间体的多个并行损耗须合并为单一 \(\xi\)，不可逐通道独立 softplus 后相加。

```text
RPH-P 声明的特征槽位 x1..xn ──→ [Ridge | GAM | NAM | MLP | KAN | GP | Low-rank | Symbolic]
                                        │
                                        ▼  统一物理输出接口 ξ_m = log(k_loss / k_prod)
                          ┌──────────────────────────────┐
                          │ 冻结物理计算层：Y_m = exp[−softplus(ξ_m)] │
                          └──────────────────────────────┘
                                        │
                                        ▼  实验似然 L_obs → 反向传播至 θ
```

\[
\widehat Y=\mathcal O_{\mathrm{phys}}\circ\mathcal F_\theta
\]

Ridge、NAM、KAN 使用相同输入、输出物理量与动力学骨架时，预测差异可归因于函数逼近能力或物理结构本身。**无约束 RF/XGBoost 只能存在于独立 Benchmark 对照，不得作为正式模型替换物理方程。**

### 7.4 五种训练任务与数据前提

| Task | 学习对象 | 最低监督信息 | 缺失时 |
|---|---|---|---|
| M-A | 本征多保真能垒修正 | L4–L1 配对 QC | 不启动 |
| M-B | 相对环境能垒修正 | rr/dr/er + 条件 | 不启动 |
| M-C | 有效竞争损耗 | 产率、转化率 | 可启动（文献数据） |
| M-D | 独立基元动力学参数 | 时间曲线、副产物、浓度梯度 | **不得声称得到微观速率** |
| M-E | 低维物理关系发现 | 已验证闭合函数 + 独立实验 | 不启动 |

文献仅有终态产率时，M-C 可训练有效损耗模型；**不得**进入 M-D。

### 7.5 参数可辨识性门控

对 \(Y=Y_{\mathrm{gen}}\,Y_{\mathrm{cycl}}\,Y_{\mathrm{surv}}\)，实验仅报告 \(Y=0.60\) 时，“生成受限 / 环化竞争 / 后演化损耗”三种机制均可给出 0.60。物理架构本身不解决此问题。

RPH-M 必须用灵敏度矩阵、Fisher 信息、profile likelihood、参数后验相关性判断哪些参数可独立恢复。

**四种解释等级**：

| 等级 | 可输出的科学结论 | 必需证据 |
|---|---|---|
| `PREDICTIVE_ONLY` | 可预测实验结果 | OOF 指标 |
| `EFFECTIVE_ATTRIBUTION` | 可解释总有效损耗或相对物理效应 | 同折对照 + 稳定性 |
| `PARAMETER_IDENTIFIED` | 对应微观参数已辨识 | IdentifiabilityReport 通过 |
| `MECHANISM_VALIDATED` | 机理经独立计算与实验验证 | H4 证据 |

每条机理解释必须携带解释等级与不确定性。

### 7.6 输出契约

`ModelFitArtifact`、`BenchmarkReport`、`IdentifiabilityReport`、`PhysicalAttributionReport`、`ResidualTriageTicket`、`ExperimentDesignProposal`、`ScientificLawCandidate`。

---

## 8. 核心耦合桥梁：三级物理方程 IR

### 8.1 为什么要拆分

直接把每阶段定义为 `SOFTPLUS_LINEAR` 混合了三个概念：(1) 反应网络的物理规律；(2) 特定条件下的动力学约化；(3) 未知函数的 ML 实现。不拆分则更换 MLP/NAM/KAN 需重编译方程，且无法支持有限时间、二聚与可逆反应。

### 8.2 三级 IR

| 级 | 名称 | 内容 | 定义权 |
|---|---|---|---|
| Level 1 | `ReactionGraphIR` | 物种、基元反应、化学计量、竞争拓扑、立体化学 | RPH-P |
| Level 2 | `KineticEquationIR` | \(\dot{\mathbf c}=\mathbf S\mathbf v\)、质量作用、速率映射、观测算符 | RPH-P |
| Level 3 | `DissipationEquationSpec` | 竞争归一化、乘性损耗、闭合函数接口、适用条件 | RPH-P |

RPH-F 按 IR 读取特征槽位；RPH-M 将 IR 编译为可微后端。**更换闭合函数实现只改训练配置，不改反应图与物理方程。**

### 8.3 四种动力学求解模式

| Mode | 求解方式 | 适用网络 | 适用条件 |
|---|---|---|---|
| K0 | 闭式乘性损耗 | 不可逆串联阶段、有效终态竞争 | 恒定有效速率、阶段不可逆、无产物互变、终态或有效完成 |
| K1 | 矩阵指数/预解算子 | 线性或拟一级网络 | 线性速率律、系数恒定 |
| K2 | 拟稳态非线性约化 | 原位活性中间体、二聚竞争 | 中间体时间尺度远快于外源变化 |
| K3 | 完整质量作用 ODE | 可逆、动态浓度、产物后演化 | 无（通用） |

**K0 的基本恒等式**。对同一中间体上“生产 \(k\) vs 损耗 \(d\)”的一级不可逆恒速竞争：

\[
\xi=\log\frac{d}{k},\qquad
\mathcal L=\operatorname{softplus}(\xi)=\log\Big(1+\frac{d}{k}\Big),\qquad
Y=\frac{k}{k+d}=e^{-\mathcal L}
\]

这是精确恒等式，不是近似。前提：两通道均为一级/准一级（双分子捕集须 \([D]_{\mathrm{eff}}\) 恒定）、不可逆、\(k,d\) 为常数；前指数与传输系数之比须纳入 \(\xi\)。**\(\xi<0\) 时 \(\mathcal L\approx e^{\xi}=d/k\neq0\)**，不能视为无损耗。

**并行与序贯的加法规则**。同一中间体上的 \(n\) 个并行一级损耗 \(d_1,\dots,d_n\)：

\[
\mathcal L_{\mathrm{parallel}}=\log\Big(1+\sum_{j}\frac{d_j}{k}\Big)
\;\neq\;\sum_j\log\Big(1+\frac{d_j}{k}\Big)
\]

例：\(k=d_1=d_2\) 时真值 \(\ln3=1.099\)，逐通道相加得 \(\ln2+\ln2=1.386\)，系统性高估。**规则：并行 = 先合速率再取一次 log；序贯（作用于不同物种或顺序阶段）= 各 log 相加。** Equation Spec 中每个损耗项必须标注 `aggregation: PARALLEL | SEQUENTIAL` 与所属中间体；G4 对此做一致性校验。

**多阶段乘性分解**仅在阶段按序作用于前一级幸存者、且各阶段 \(\mathcal L\) 为常数时成立：

\[
-\log Y_\infty=\sum_m\mathcal L_m,\qquad Y_\infty\in(0,1)
\]

由于 \(\operatorname{softplus}>0\) 严格，\(Y=1\) 不可达；若 Stage 2 分支项使用未归一化的 Boltzmann 比，\(Y\) 可 >1，故 Stage 2 必须使用归一化分支概率 \(k_{\mathrm{prod}}/\sum_\ell k_\ell\)。

**K1**（线性瞬态网络）。记 \(Q\) 为瞬态子块上的生成矩阵，\(\boldsymbol\pi_0\) 为归一化初态分布，\(B\) 为瞬态→吸收态的速率矩阵（与路线图 §5.4 的 \(A\)、\(\boldsymbol\alpha\)、\(B\) 记法一致，此处 \(A\equiv Q\)）：

\[
\mathbf Y(t)=\boldsymbol\pi_0(-Q)^{-1}\big(I-e^{Qt}\big)B,\qquad
\mathbf Y_\infty=\boldsymbol\pi_0(-Q)^{-1}B
\]

成立条件：\(dx/dt=Qx\) 一级恒速；产物为吸收态；\(Q\) 为 Hurwitz（全部瞬态衰减）。**若网络含稳定副产物（trap），\(Q\) 有零特征值，\((-Q)^{-1}\) 不存在**——trap 必须作为吸收态进入 \(B\)，而非留在 \(Q\) 内。AM0 必须用 K1 与 K3 互相校验。

**K2**（偶极体 D 的拟稳态约化）。设亲偶极体 A、线性损耗 \(k_l\)、二聚 \(2D\to D_2\)（约定 \(-d[D]/dt|_{\mathrm{dim}}=2k_dD^2\)；若约定为 \(k_dD^2\)，下式系数 8 改为 4）：

\[
\frac{dD}{dt}=J_D-k_cAD-k_lD-2k_dD^2
\]

令 \(a=k_cA+k_l>0\)，拟稳态 \(\dot D\approx0\) 给出 \(D_{\mathrm{ss}}=a[\sqrt{1+\chi}-1]/(4k_d)\)，其中

\[
\chi=\frac{8k_dJ_D}{a^{2}}\quad(\text{无量纲}),\qquad
\eta_{\mathrm{cycl}}=\frac{k_cA\,D_{\mathrm{ss}}}{J_D}=\frac{k_cA}{a}\cdot\frac{2}{1+\sqrt{1+\chi}}
\]

量纲：\(k_cA,k_l\) 为 s\(^{-1}\)，\(k_d\) 为 M\(^{-1}\)s\(^{-1}\)，\(J_D\) 为 M·s\(^{-1}\)，\(\chi\) 无量纲。数值校验：\(k_cA=k_l=k_d=J_D=1\) 时 \(D_{\mathrm{ss}}=0.366\)，\(\eta=0.366\)，三通道通量 \(0.366+0.366+0.268=1\) 闭合。

**K2 的定义域与限制**（必须在 Equation Spec 中声明）：

- \(\chi\in[0,\infty)\)，\(\eta_{\mathrm{cycl}}\in[0,1)\)；\(\chi\to0\) 退化为一级分支 \(k_cA/a\)，\(\chi\to\infty\) 趋 0。
- \(\eta_{\mathrm{cycl}}\) 是 **D 的分支比**，不是前体产率；前体→D 的生成概率须另乘。
- \(\eta_{\mathrm{cycl}}\) 依赖 \(J_D\) 与 \(A\)，批次反应中 \(A\) 随时间下降，故 \(\eta_{\mathrm{cycl}}\) 是**瞬时值**；总产率须按 \(J_D(t)\) 加权时间平均。
- **K2 结果不得写回 K0 的常数 \(\xi_m\)**。二聚为二级过程，\(d_{\mathrm{eff}}=k_l+2k_dD_{\mathrm{ss}}\) 依赖上游 \(J_D\)，K1/K2 耦合；乘性叠加只是弱耦合近似。含二聚的网络应直接用 K3 求解。
- 隐含条件：QSSA（\(D\) 寿命 \(\ll J_D\)、\(A\) 变化时标）；\(J_D\) 为零级恒定源；全部不可逆；\(D_2\) 不返回 \(D\)。

**RPH-M 学习的是速率参数或物理闭合函数，不需要重新发明动力学方程。**

### 8.4 升级后的 DissipationEquationSpec [拟议]

核心修改：把 `functional_form: SOFTPLUS_LINEAR` 拆成 `physical_operator`（化学动力学过程）与 `closure.allowed_models`（可 Benchmark 的 ML 算法）。

```yaml
schema_version: "2.0.0"
equation_spec_id: "eq_cx_32_v2"
graph_revision: "sha256:..."
compiler_version: "rph-p/5.0"
execution_mode: PREDICTIVE          # PREDICTIVE | EXPLANATORY

physics:
  topology: THREE_STAGE_REACTION_NETWORK
  solver: SEQUENTIAL_COMPETITION
  reduction_mode: K0
  validity_conditions:
    - CONSTANT_EFFECTIVE_RATES
    - IRREVERSIBLE_STAGE_TRANSITIONS
    - NO_UNMODELLED_PRODUCT_INTERCONVERSION
    - TERMINAL_OR_EFFECTIVELY_COMPLETE_REACTION

observables:
  - {id: Y_TOTAL, type: TARGET_PRODUCT_YIELD}
  - {id: DR, type: PRODUCT_GROUP_RATIO, groups: [DIASTEREOMER_A, DIASTEREOMER_B]}
  - {id: RSM, type: RESIDUAL_STARTING_MATERIAL}

channels:
  - channel_id: STAGE1_EFFECTIVE_LOSS
    physical_operator: COMPETING_RISK
    intermediate: S1_ACTIVE_NITRONE           # 损耗所属的活性中间体
    aggregation: SEQUENTIAL                   # PARALLEL | SEQUENTIAL（§8.3）
    parameter: {name: LOG_RATE_RATIO, unit: DIMENSIONLESS, domain: REAL}
    closure:
      id: F_STAGE1_RISK
      allowed_models: [LINEAR, GAM, NAM, MLP, KAN]
      feature_slots:
        - s1.activation_barrier
        - s1.activator_redox_potential
        - s1.activator_activity
    observation_links: [RSM, Y_TOTAL]
    identifiability:
      requirement: INDEPENDENT_CONVERSION_DATA
      fallback: EFFECTIVE_TOTAL_LOSS

  - channel_id: STAGE2_COMPETITION
    physical_operator: TST_COMPETITIVE_FLUX
    normalization: BRANCH_PROBABILITY           # k_prod / Σk，非 Boltzmann 比
    productive_edges: [R2_FUSED_EXO, R2_FUSED_ENDO, R2_BRIDGED_EXO]
    competing_edges: [R2_SIDE_15_H]             # 仅一级/准一级边
    second_order_edges: [R2_DIMER_TRAP]         # 二级边，solver ≥ K2，不入 K0
    environment_closure:
      id: F_SOLVENT_BARRIER_CORRECTION
      output_unit: kcal/mol
      allowed_models: [LINEAR, NAM, LOW_RANK]
      feature_slots:
        - env.kamlet_pi_star
        - env.kamlet_alpha
        - env.kamlet_beta
        - ts.dipole_moment_change
    concentration_operator: {id: MASS_ACTION, reaction_order_source: GRAPH}

  - channel_id: STAGE3_SURVIVAL
    physical_operator: PRODUCT_SURVIVAL
    aggregation: SEQUENTIAL
    activation: {graph_status: CANDIDATE_OR_VERIFIED, required_role: PRODUCT_DEGRADATION}
    closure:
      id: F_PRODUCT_STABILITY
      output: LOG_RATE_SCALE
      allowed_models: [LINEAR, GAM, NAM]
      feature_slots:
        - s3.product_oxidation_potential
        - s3.product_acid_sensitivity

observation_model:
  yield_likelihood: CENSORED_GAUSSIAN
  ratio_likelihood: LOG_RATIO_INTERVAL
  missing_observations: MASKED

constraints:
  mass_conservation: REQUIRED
  nonnegative_concentration: REQUIRED
  thermodynamic_consistency: WHERE_APPLICABLE
  feature_slot_isolation: REQUIRED
  target_leakage_check: REQUIRED
```

### 8.5 原始三阶段设计的科学修订

| 原始设计 | 修订 | 理由 |
|---|---|---|
| `[L_conv^(1) + L_trap^(1)]` 两个 Stage 1 损耗直接相加 | 若二者作用于**同一**中间体，改为 \(\log(1+(k_{\mathrm{conv}}+k_{\mathrm{trap}})/k)\)；只有作用于不同物种或顺序阶段才可加 | 逐通道相加得 \(\log(1+a+b+ab)>\log(1+a+b)\)，系统性高估 |
| RSM% 直接监督 Stage 1 转化损耗 | RSM 由残余前体浓度算符生成。\(X(t)=1-\mathrm{RSM}(t)\) 在系统对前体封闭、RSM 归一化到 \(t=0\)、测量对前体特异时**按定义即前体转化率**，不需要化学计量；化学计量是把转化率换成**产率**时才需要。前体转化率 ≠ 偶极体生成效率 | 前体也可能直接流向其他副产物 |
| 生成越吸热，未转化损耗越大 | 对**同一中间体参考下的有效能垒差** \(\Delta G^\ddagger_{\mathrm{prod}}-\Delta G^\ddagger_{\mathrm{loss}}\) 施加单调性；反应热与转化率无普适单调关系。可逆步中 \(\Delta G^\ddagger_{\mathrm{rev}}=\Delta G^\ddagger_{\mathrm{fwd}}-\Delta G^\circ\)，反应热经逆速率进入损耗，属平衡限制而非动力学耗散 | 动力学由能垒而非反应热决定 |
| 无副反应节点即关闭损耗 | 区分 `EXCLUDED` / `UNEXPLORED` / `CANDIDATE` 三种状态 | 未探索 ≠ 不存在 |
| 二聚边直接加入 Boltzmann 分母 | 二聚为二级过程，不得写为 K0 常数 \(\xi\)；含二聚网络用 K2（瞬时分析）或 K3（产率）求解 | 双分子速率量纲不同，且 \(d_{\mathrm{eff}}\) 依赖 \(J_D\) |
| Stage 3 统一乘性生存 | 产物差向异构化、逆反应或互变时使用产物演化矩阵或 ODE | 乘性生存假设不可逆且无互变 |
| 术语“耗散” | 本规范中 \(-\log Y\) 统一称**对数产率损失**（log-yield loss），不称热力学耗散 | 避免与热力学耗散混淆 |

**环境作用原则**：禁止无物理依据的跨槽读取，但允许经机理证明的环境作用进入相应基元过程。溶剂可调控单分子环加成能垒；氧化剂若经配位、离子对或改变活性物种身份影响 dr，须明确建图。

### 8.6 适用条件与量纲检查表

| 公式 | 隐含条件 | 量纲 | AM0 校验项 |
|---|---|---|---|
| \(Y=k/(k+d)=e^{-\mathcal L}\) | 同一中间体、一级不可逆恒速、\(\kappa\) 比纳入 \(\xi\) | \(\xi,\mathcal L\) 无量纲 | 与 ODE 终态一致 |
| \(\mathcal L_{\mathrm{parallel}}=\log(1+\sum_j d_j/k)\) | 同一中间体、所有 \(d_j\) 与 \(k\) 恒定一级 | \(d_j/k\) 无量纲 | \(k=d_1=d_2\) 时得 \(\ln3\) |
| \(-\log Y_\infty=\sum_m\mathcal L_m\) | 阶段按序、各 \(\mathcal L_m\) 常数、无并行 | 无量纲 | 仅对 SEQUENTIAL 项求和 |
| K1 \(\mathbf Y(t)\) | \(Q\) Hurwitz、产物为吸收态、速率恒定 | \((-Q)^{-1}\) 具时间量纲 | 含 trap 时 trap 入 \(B\) |
| K2 \(\eta_{\mathrm{cycl}}\) | QSSA、\(J_D\) 零级恒定、\(A\) 在 \(D\) 寿命内恒定、二聚约定 \(2k_dD^2\)、全部不可逆 | \(\chi\) 无量纲 | 通量闭合 \(\sum\eta=1\) |
| \(C_r^{Y}=\partial\log Y/\partial\log k_r\) | 局部导数、参考态固定、能垒参考同一中间体 | 无量纲 | **\(\sum_r C_r^{Y}=0\)，\(\sum_r C_r^{\mathrm{sel}}=0\)** |

**控制系数守恒检查**：产率与选择性对全部速率的整体缩放不变，故所有控制系数之和必为零（例：\(Y=k/(k+d)\) 时 \(C^{Y}_{k}=d/(k+d)\)，\(C^{Y}_{d}=-d/(k+d)\)）。这是 K3 自动微分实现的必备单元测试；K2 集总为 \(d_{\mathrm{eff}}\) 后该守恒不再严格成立，须在报告中标注。

---

## 9. RPH-Orchestrator：确定性科研控制平面

### 9.1 版本化动态 DAG

\[
\mathcal D=(\mathcal T,\mathcal E_{\mathrm{dependency}})
\]

每个任务拥有：确定的输入资产与版本、依赖条件、资源预算与优先级、幂等执行身份、输出契约与验收程序。

**前向研究链是 DAG；反向发现不在原 DAG 中形成循环，而是创建新版本 DAG 并复用旧版本已验证资产。** 下游新证据触发图版本升级时，只重算新增或失效的依赖项。

| 模块 | 基本执行对象 | 批处理/共享对象 |
|---|---|---|
| RPH-E | 文献、实验记录 | 文献库、检索主题 |
| RPH-P | 反应、机理假设 | 反应模板、反应族 |
| RPH-C | 物种、构象、反应边 | 全局计算任务池 |
| RPH-F | 特征、路径、反应张量 | 数据集特征视图 |
| RPH-M | 数据集、训练折、模型配置 | 反应族模型与 Benchmark |

### 9.2 三层状态机

**第一层 Reaction Revision 状态**

```text
E_VERIFIED → P_COMPILED → C_BASE_READY → C_TARGET_READY → F_ASSEMBLED
```

`C_BASE_READY` 表示最低必要计算完成；`C_TARGET_READY` 表示当前研究目标所需计算完成。**不等待低优先级副反应和 L1 结束即可训练第一代模型。**

**第二层 Task 状态**

```text
PENDING → READY → LEASED → RUNNING → SUCCEEDED
异常：RETRYABLE_FAILED | PERMANENT_FAILED | DISCOVERY_REPORTED
      BLOCKED | BUDGET_EXHAUSTED | STALE | CANCELLED
```

**第三层 Dataset / Model 状态**

```text
SNAPSHOT_FROZEN → BENCHMARK_RUNNING → FITTED → IDENTIFIABILITY_CHECKED
               → TRIAGED → REPORT_PUBLISHED
```

`M_EXPLAINED` **不是**单条反应的永久终态：RPH-M 在反应族数据集上估计共享参数；同一反应可参与多个模型；新资产可改变解释。每个模型版本生成独立的 `ReactionExplanation`，声明其引用的数据、图、参数与证据版本。

### 9.3 主循环：事件归约器 + 纯函数规划器

```python
def orchestrator_tick(blackboard, policy):
    for event in blackboard.read_unprocessed_events():
        state = blackboard.load_state(event.scope)
        new_state = reduce_event(state, event, policy)        # 纯函数
        intents = plan_tasks(new_state, policy)                # 纯函数
        blackboard.commit_transition(event, new_state, intents)
    for task in stable_priority_sort(blackboard.list_ready_tasks()):  # 纯函数
        if resource_manager.can_allocate(task):
            dispatch(task, blackboard.claim_task(task))
```

`reduce_event`、`plan_tasks`、`stable_priority_sort` **不含任何 LLM 调用**。中控不分析机理为何失败，不解释残差；只依事件类型、证据状态、固定阈值、优先级与预算路由任务。

### 9.4 反向闭环路由

五条闭环均为 Orchestrator 的事件路由，非 Agent 直接通信：

| 闭环 | 路由 | 触发 | 科学任务 |
|---|---|---|---|
| Loop 1 | P → E | G0/G3 缺失手性、产物不可达、缺操作协议 | 文献完整性与结构纠错 |
| Loop 2 | C → P | `ERR_CONCERTED_COLLAPSE`、`ERR_IRC_MISMATCH`、中间体平面化 | 势能面拓扑发现 |
| Loop 3 | M → P | 残差触发 + 候选假设 `MISSING_SIDE_PATHWAY` | 未知竞争机理探索 |
| Loop 4 | M → F/C | Möbius 交互显著 / 精度消融结果 | 特征、理论精度与耦合结构改进 |
| Loop 5 | M → E | 候选假设 `OBSERVATION_MISMATCH` | 观测语义与报告误差审查 |

**Loop 2 修正**：新路径**不原地注册**进二分图。Orchestrator 创建 `graph_vN+1`，`DissipationEquationSpec` 相应升版，仅新派生边进入 RPH-C 队列。

### 9.5 残差触发与竞争假设

不再使用单一 25% 绝对残差作为判据。折外标准化残差：

\[
r_i=\frac{\hat Y_i^{\mathrm{OOF}}-Y_i^{\mathrm{exp}}}{\sqrt{\sigma_{i,\mathrm{obs}}^2+\sigma_{i,\mathrm{model}}^2}}
\]

**前提**：OOF 须为真正的分组折外（同实验、同底物同折），否则 \(\sigma_{\mathrm{model}}\) 与 \(\sigma_{\mathrm{obs}}\) 相关；\(\sigma_{i,\mathrm{model}}\) 为该点的**预测方差**（后验或集成），不是训练残差方差；残差与方差须在同一空间——模型在对数产率空间而实验在产率空间时，传播 \(\sigma_{\mathcal L}\approx\sigma_Y/Y\) 并处理 0/1 边界。\(Y^{\mathrm{exp}}\) 若为分离产率，残差混入回收损失（对应路线图 CF-Q），不能全部归因于动力学。

第一代触发：\(|\hat Y_i-Y_i^{\mathrm{exp}}|>0.15\) **且** \(|r_i|>3\)。阈值为初始策略，须按重复实验与 OOF 校准；\(r\sim N(0,1)\) 的解释需近态假设与嵌套 CV。

**残差不直接跳到唯一化学解释**。RPH-M 输出可区分的竞争假设集合：

| 假设 | 最小验证行动 | 路由 |
|---|---|---|
| H1 实验数据语义错误 | 重读 SI、核查产率类型 | RPH-E |
| H2 本征能垒不准确 | 提升关键路径理论等级 | RPH-C |
| H3 Stage 1 竞争损耗 | 扩展前体活化/氧化副反应图 | RPH-P |
| H4 Stage 2 缺副反应 | 搜索二聚、重排、竞争路径 | RPH-P |
| H5 Stage 3 产物不稳定 | 构建降解/互变网络 | RPH-P |
| H6 环境调质不足 | 检查底物–条件交互 | RPH-F |

### 9.6 反向工单契约

```yaml
ticket_id: "triage_0031"
scope:
  reaction_id: "rxn_0321"
  graph_revision: "graph_v1"
  model_revision: "model_v3"
  dataset_snapshot: "dataset_v4"
trigger: {type: OOF_POSITIVE_RESIDUAL, yield_error_pp: 25, standardized_residual: 3.47}
hypotheses:
  - hypothesis_id: H4
    type: MISSING_SIDE_PATHWAY
    supporting_evidence: [low_residual_starting_material, validated_productive_ts]
    contradicting_evidence: []
    required_action: {route: RPH_P, capability: EXPAND_SIDE_REACTION_GRAPH}
  - hypothesis_id: H1
    type: OBSERVATION_MISMATCH
    required_action: {route: RPH_E, capability: VERIFY_YIELD_SEMANTICS}
budget: {max_new_edges: 4, max_core_hours: 100, max_revision_depth: 2}
status: PROPOSED
```

Orchestrator 依确定性策略决定先验证哪个假设。第一代采用规则化贪心启发式：

\[
\mathrm{Priority}(a)=\frac{\widehat{\mathrm{ValueOfInformation}}(a)}{\widehat{\mathrm{Cost}}(a)+\epsilon}
\]

其中 ValueOfInformation 以“预期减少的错误决策损失”度量，而非纯熵减——对不影响任何决策的参数求信息，即使信息增益大也无价值。\(\epsilon\ll\) 典型成本（否则低成本动作被统一压为 \(\epsilon\)）；这是单步 myopic 策略，批量任务应取边际增益/成本。TS/IRC 计算的 VoI 不应按“确认主导损耗通道”估算——它只能确认路径存在，不能确认主导（§10.3）。第一代用规则化证据等级、预期辨识能力与成本估计代替贝叶斯 VoI。

### 9.7 物理归因三类报告

**第一类：基元损耗谱**。满足乘性分解条件时 \(-\log Y=\sum_m\mathcal L_m\)，可精确输出各阶段对数产率损失。示例（虚构参数，仅示报告形式）：

```text
预测总产率 Y = 60.7%    累计对数产率损失 ΣL = 0.500
  Stage 1 · 前体活化（SEQUENTIAL，中间体 P）           0.080
  Stage 1 · 竞争氧化（PARALLEL，与上一项同中间体，已合并）  0.070
  Stage 2 · 区域/立体竞争（BRANCH_PROBABILITY）          0.110
  Stage 2 · 偶极体二聚（K2 瞬时项，不入 K0）              0.200
  Stage 3 · 产物降解（SEQUENTIAL）                        0.040
```

同一中间体的并行竞争过程**不能**未经证明就拆成独立 softplus 项：

\[
\mathcal L_{\mathrm{parallel}}=\log\Big(1+\sum_j\frac{d_j}{k}\Big)\neq\sum_j\log\Big(1+\frac{d_j}{k}\Big)
\]

此类网络应优先报告各路径实际通量或显式归因规则，不得把人为分摊解释为独立物理事实。损耗谱中每项须标注 `PARALLEL | SEQUENTIAL` 与所属中间体。

**第二类：反应动力学控制谱**

\[
C_r^{Y}=\frac{\partial\log Y}{\partial\log k_r},\qquad
C_r^{\mathrm{sel}}=\frac{\partial\log rr}{\partial\log k_r}
\]

由自动微分直接计算。与 Campbell 的 Degree of Rate Control 思想相近，但针对有限时间产率与选择性定义，不等同于经典稳态速率控制系数。前提：\(Y,rr>0\)；局部无穷小导数、参考态固定；各能垒参考同一中间体（若 \(\Delta G^\ddagger_{\mathrm{RR}}\)、\(\Delta G^\ddagger_{\mathrm{DR}}\) 相对于不同反应物构象，扰动会耦合构象自由能）。

**守恒检查**：产率与选择性对全部速率的整体缩放不变，故 \(\sum_r C_r^{Y}=0\)、\(\sum_r C_r^{\mathrm{sel}}=0\)。这是控制谱的必备数值校验与可辨识性约束；K2 集总后不严格成立，须标注。控制谱需附参数辨识状态；未辨识参数的控制系数只能作为 `EFFECTIVE_ATTRIBUTION`。

**第三类：物理反事实**

\[
Y_{\mathrm{counterfactual}}=\mathcal O_{\mathrm{phys}}(\theta,z')
\]

每条反事实附：预期产率变化、主导参数变化、竞争通量变化、不确定性区间、可证伪实验现象。

---

## 10. 科学验证防火墙

### 10.1 三套独立数据空间

| 空间 | 用途 | 允许反向闭环 |
|---|---|---|
| Discovery Set | 残差分析、机理拓展、特征发现、公式调整、训练 | 是 |
| Development Validation Set | 架构选择、超参数、物理模型复杂度 | 限定 |
| Sealed Test Set | 架构冻结后独立预测 | **否** |

60/20/20 为示意比例；实际优先按反应骨架、文献来源、试剂分组划分。被反向闭环用于修改机理的反应**永久退出** Sealed Test。发现的规律进入下一代冻结模型，经新的独立实验验证。

### 10.2 三种 Benchmark

| Benchmark | 核心问题 | 允许反向闭环 |
|---|---|---|
| B1 Predictive | 能否预测未知反应 | 不允许读取测试标签 |
| B2 Discovery | 能否自主找到隐藏机理 | 允许 |
| B3 Intervention | 新机理能否指导独立实验 | 假设冻结后验证 |

B2 成功指标不只是 RMSE 下降：正确机理是否进入候选集、新路径是否有 TS/IRC 证据、能否排除竞争解释、能否预测未用于发现的现象、算力成本是否合理。

### 10.3 机理晋升门槛

| 级 | 状态 | 含义 |
|---|---|---|
| H0 | Hypothesized | Agent 提出候选 |
| H1 | Chemically Admissible | 通过反应图与计量审核（G0–G2） |
| H2 | Computationally Supported | 具有驻点与路径证据（TS/IRC） |
| H3 | Dynamically Relevant | 动力学与参数分析支持显著作用 |
| H4 | Experimentally Validated | 独立实验干预或观测验证 |

**TS/IRC 验证只证明路径在给定理论模型（方法/基组/参考相/构象）下存在**——且需 TS 为一阶鞍点、IRC 两端落到预期极小值。它**不**证明：能垒动力学可达、构象熵/预组织已纳入、未找到的通道不更低、前指数大小、该路径主导实验损耗。实验损耗归因需副产物质量平衡、捕获实验、KIE 等独立证据。只有 H3、H4 具备较强动力学归因与化学解释能力。

---

## 11. Blackboard 与资产治理

### 11.1 存储架构

| 组件 | 内容 | 技术 |
|---|---|---|
| SQLite Blackboard | 科学对象、事件、依赖、任务状态、版本、哈希 | WAL；单写者；短事务 |
| Artifact Store | XYZ、ORCA 输出、GBW、IRC、张量、模型权重 | 文件系统 |
| SHA256 Content Addressing | 数据库记录 ↔ 物理文件 | 不可变哈希 |

**不**将波函数、IRC 轨迹、模型权重作为 BLOB 写入 SQLite。WAL 允许读写并发但**仍只有一个写事务**；长读事务会阻碍 checkpoint。

### 11.2 核心表 [拟议；`calc_tasks`/`job_attempts` 现状已有]

| 表 | 职责 |
|---|---|
| `reaction_records` / `record_revisions` | 实验记录身份与不可变版本 |
| `observations` / `evidence_items` | 观测与证据 |
| `species` | 全局化学物种注册 |
| `graph_revisions` / `pathway_edges` | 反应图与机理假设版本 |
| `equation_specs` | 物理方程 IR 与编译版本 |
| `calc_tasks` [现状 `jobs`] / `calc_artifacts` | 计算工单与资产 |
| `feature_artifacts` / `feature_registry` | 特征张量与注册 |
| `dataset_snapshots` / `split_manifests` | 训练快照与划分 |
| `model_runs` | 训练与参数版本 |
| `diagnostic_tickets` / `agent_decisions` | 工单与决策记录 |
| `events` | 追加式事件日志 |
| `task_dependencies` / `resource_leases` [现状 `jobs.lease_*`] | 动态 DAG 与租约 |
| `policy_revisions` | 策略与预算版本 |

三个基础概念：**Immutable Artifact、Append-only Event、Versioned Scientific Object**。

### 11.3 ResearchRunManifest [拟议]

五元组 \((H_E,H_P,H_C,H_F,H_M)\) 作为报告摘要；完整复现需：

```yaml
research_run_id: "run_2026_001"
evidence:    {record_hash: "sha256:..."}
mechanism:   {graph_hash: "sha256:...", equation_hash: "sha256:..."}
computation: {calculation_manifest_hash: "sha256:..."}
features:    {feature_registry_hash: "sha256:...", tensor_manifest_hash: "sha256:..."}
modelling:
  dataset_snapshot_hash: "sha256:..."
  split_manifest_hash: "sha256:..."
  model_config_hash: "sha256:..."
  trained_artifact_hash: "sha256:..."
control:
  orchestrator_policy_hash: "sha256:..."
  agent_decision_set_hash: "sha256:..."
environment:
  software_lock_hash: "sha256:..."
  random_seed: 42
  numerical_backend: CPU
```

**内容哈希验证资产是否被修改，但 SQLite WAL 不是不可篡改账本。** 需要更强审计时：事件链含前一事件哈希、定期外部签名快照、独立备份。

### 11.4 三种执行模式与三层复现

| 模式 | 行为 |
|---|---|
| `REPLAY` | 禁止 LLM；只重放已验证决策 |
| `DISCOVER` | 缓存未命中时允许新假设 |
| `REVIEW` | 重新评估既有决策，创建新版本 |

| 复现层级 | 目标 | 保证手段 |
|---|---|---|
| 决策复现 | 相同已缓存决策 | 决策哈希 + REPLAY |
| 结构复现 | 相同图、方程、DAG | 确定性编译与规划 |
| 数值复现 | 相同环境确定性运行，或跨环境满足容差 | 固定种子、确定性算法、容差声明 |

**不**承诺跨硬件、跨版本逐位一致。

---

## 12. 待决事项与资源调度

### 12.1 Wave 0 必须裁决的既有冲突 [待决]

| 编号 | 冲突 | 选项 | 建议 |
|---|---|---|---|
| D-1 | [现状] `v5:` 配置对 L4–L1 全部作业设 `solvent: acetone / CPCM`，与 `reference_phase: gas` 及“C 默认气相本征”红线矛盾 | (a) 改为气相默认 + 独立 `CPCM` profile；(b) 明确接受 CPCM 为 V5 本征定义并更新所有文档 | **(a)**。需新增 `profile_id` 并重审已产出资产；不得静默切换 |
| D-2 | [现状] `synthetic: bool` 为可选字段，训练入口未拒绝合成资产 | 引入三值 `execution_mode` 并在 M0/F3 入口硬拒绝 | 采纳 |
| D-3 | [现状] `F3` 多步路径能垒按 `sum_of_step_barriers` 聚合 | 保留为特征；P4 编译完整能量序列供 K1–K3 使用 | 采纳；特征与方程分离 |
| D-4 | 命名：路线图用 `CF-E/M/L/...`，本规范用 `closure.id` | 以 `closure.id` 为契约键，`CF-*` 为路线图别名 | 采纳 |
| D-5 | 二聚速率常数约定：\(-d[D]/dt=2k_dD^2\) 还是 \(k_dD^2\)，决定 \(\chi\) 系数为 8 或 4 | 全项目统一采用 \(2k_dD^2\)（消耗速率），并在 Equation Spec 中显式声明 | 采纳；AM0 测试锁定 |
| D-6 | 线性网络记法：路线图 §5.4 用 \(A\)（生成矩阵）、\(\boldsymbol\alpha\)（初态）、\(B\)（吸收通量）；本规范 §8.3 用 \(Q\)、\(\boldsymbol\pi_0\)、\(B\) | 代码契约采用 \(Q/\pi_0/B\)（相位型分布标准记法），文档两处互相注明等价 | 采纳 |

### 12.2 三资源池 [拟议]

| 资源池 | 使用模块 | 主要任务 |
|---|---|---|
| Control Pool | Orchestrator、E、P、Agent 钩子 | 数据库、文献、语义分析、构图 |
| Quantum Pool | C | CREST、xTB、ORCA、Shermo |
| Analytics Pool | F、M | 波函数分析、特征、训练、Benchmark |

示例（32 核 / 128 GB）：Control 2 核 8 GB；Quantum 24 核 88 GB；Analytics 4 核 16 GB；系统保留 2 核 16 GB。按真实工作站调整。

资源管理要求：CPU 与内存双 token；I/O 与磁盘预算；全局租约与心跳；超时与进程树终止；防止 OpenMP/MPI/BLAS 嵌套并行；Worker 崩溃恢复与幂等提交。ORCA 以任务级内存监控与 OS 硬限制为准。[现状] `v5.resources` 已有 `total_cores/total_memory_gb/cores_per_worker` 雏形。

### 12.3 分层回溯预算 [拟议]

```yaml
budgets:
  numerical_retry:   {max_attempts: 3}
  strategy_retry:    {max_attempts: 2}
  scientific_revision: {max_depth: 2, max_new_edges_per_revision: 5}
  reaction_budget:   {max_core_hours: 200}
  family_budget:     {max_core_hours: 10000}
  agent_budget:      {max_uncached_decisions: 20}
```

数值重试不产生新科学假设，**不消耗**机理回溯额度。

### 12.4 终止状态

| 状态 | 含义 |
|---|---|
| `CONVERGED` | 达到预定义预测与解释标准 |
| `PARTIALLY_EXPLAINED` | 部分物理过程已验证 |
| `UNIDENTIFIABLE` | 当前数据不能辨识相关参数 |
| `UNRESOLVED_MECHANISM` | 探索后仍有无法解释的现象 |
| `BUDGET_EXHAUSTED` | 触及预算 |
| `EVIDENCE_CONFLICT` | 证据矛盾未解决 |
| `REQUIRES_EXPERIMENT` | 继续计算无法区分假设 |

**不**将两轮后仍无法解释的反应标记为 `SUSPECT_EXPERIMENTAL_ARTIFACT`。未解决可能源于缺少真正的物理机制；只有具体数据矛盾或可靠重复实验反证才升级为实验异常候选。未解决反应恰恰可能包含最有价值的新化学。

### 12.5 人工在环节点

| 节点 | 触发 |
|---|---|
| RPH-E 歧义结构卡片签字 | E3 检测到 `AMBIGUOUS`/`CONFLICTING` |
| RPH-P G3 回溯 2 轮仍与文献产物矛盾 | Loop 1 达 `max_depth` |
| RPH-M 体系打破本征–条件解耦假设 | Loop 4 高阶交互显著 |

---

## 13. 工程结构与开发波次

### 13.1 目标仓库结构 [拟议]

```text
RPH/
├── packages/
│   ├── rph-contracts/     records/ graph/ equations/ features/ events/ schemas/
│   ├── rph-blackboard/    migrations/ repositories/ artifact_store/ event_ledger/
│   ├── rph-orchestrator/  reducer/ planner/ scheduler/ resources/ policies/
│   ├── rph-e/             retrieval/ extraction/ normalization/ verification/ agent_hooks/
│   ├── rph-p/             reaction_templates/ enumerator/ graph_ir/ kinetic_ir/ equation_compiler/ validators/ agent_hooks/
│   ├── rph-c/             adapters/ fidelity/ conformers/ stationary_points/ guards/ recovery/ agent_hooks/
│   ├── rph-f/             feature_registry/ extractors/ constructors/ tensor_assembly/ reduction/ discovery/ agent_hooks/
│   └── rph-m/             physics/ closures/ models/ likelihoods/ training/ benchmark/ identifiability/ attribution/ triage/ agent_hooks/
├── policies/
├── fixtures/
├── benchmarks/
├── tests/                 contracts/ physics/ replay/ integration/ scientific_validation/
└── docs/
```

**迁移约束**：[现状] 包位于仓库根 `rph_core/v5/`、`rph_features/`、`rph_ml/`。迁移到 `packages/` 是破坏性重组，**Wave 0–1 期间不执行**；先以现有包为边界实现新模块，待契约冻结后另行评估。所有 V4 红线（`AGENTS.md`）继续有效。

### 13.2 Wave 0：统一契约冻结

唯一必须优先完成的横向基础任务。

| 共享契约 | 作用 |
|---|---|
| `VerifiedReactionRecord` | E → P |
| `ReactionGraphIR` | P → C/F |
| `KineticEquationIR` | P → M |
| `DissipationEquationSpec v2` | P → F/M |
| `CalculationManifest` | C → F |
| `StructuredFeatureTensor` | F → M |
| `DiscoveryEvent` | C → Orchestrator |
| `ResidualTriageTicket` | M → Orchestrator |
| `ResearchRunManifest` | 全链路审计 |
| `execution_mode` 三值枚举 | 全局准入 |

先用小规模黄金样例（Golden Fixtures）验证五模块对同一化学体系理解一致；之后五线用 Mock 数据独立开发。

### 13.3 Wave 1：五模块同步开发

| 线 | 核心交付 | 主要验收 |
|---|---|---|
| E | ChemEx 桥接、记录标准化、证据审核、OperationProtocol | 数据不虚构、语义准确、八种状态正确 |
| P | 反应图、机理枚举、P4 方程编译、G4–G5、软剪枝 | 图与方程严格对应、守恒与量纲正确、PREDICTIVE/EXPLANATORY 隔离 |
| C | 真实执行器、全局去重、失败三分类、DiscoveryEvent | 可靠驻点、TS/IRC、缓存键含参考相 |
| F | Registry、Constructor、Tensor Assembler、FoldFeatureView | 单位、槽位、掩码严格一致；降维限定训练折 |
| M | 可微算符、Closure Registry、Identifiability、Triage | 参数辨识、物理边界、训练可复现 |
| 共享 | Blackboard 扩展、Orchestrator 三层状态机 | 五条 Loop 全部经事件路由；REPLAY 无 LLM |

中控与黑板为共享基础设施，不重复开发五套调度器；不允许各模块自建科研状态机。

---

## 14. 端到端里程碑与验收

里程碑编号为**本规范内部**编号（AM0–AM4），与路线图的 M0–M6 为不同维度；映射见 §14.5。

### AM0：科学契约与数学正确性

**目标**：先证明系统定义正确，再进行真实化学计算。

构建参数完全已知的合成反应网络：单步一级、两阶段串联竞争、多 RR/DR 竞争、可逆、非线性二聚、产物差向异构化、参数不可辨识反例。

验收：

- 反应图 → ODE 化学计量映射正确
- 闭式解与数值积分一致（K0 vs K3；K1 vs K3；K2 瞬时通量 vs K3）
- 含 trap 的线性网络中 trap 作为吸收态进入 \(B\)，\(\mathbf Y_\infty\) 有限
- K2 通量闭合：\(\eta_{\mathrm{cycl}}+\eta_{l}+\eta_{\mathrm{dim}}=1\)
- 产率始终符合化学计量上界
- 并行损耗取单次 log（\(k=d_1=d_2\) 时 \(\mathcal L=\ln3\)），序贯损耗相加
- 控制系数守恒 \(\sum_r C_r^{Y}=0\)、\(\sum_r C_r^{\mathrm{sel}}=0\)
- 镜像及路径排列对称性测试通过
- 自动微分与有限差分梯度一致
- 合成可辨识参数在容差内恢复
- **不可辨识参数不被输出为确定机理**

不需要 DFT。可提前发现大量数学与契约错误。

### AM1：打通 E → P → C

**规模**：10 个代表性真实反应。

| 体系 | 测试能力 |
|---|---|
| 直接硝酮环加成 | 基础反应图与 TS |
| 原位偶极体生成 | Stage 1 建图、OperationProtocol |
| 氧化腈分子间环加成 | 二聚竞争 |
| 分子内硝酮环加成 | 构象与立体化学 |
| 异常路径反应 | Loop 2 机理发现 |

重点：全局去重、资产复用、IRC 跑偏回收、图版本升级（非原地注册）。

### AM2：打通 P → F → M

**规模**：30–50 个基准反应。冻结配置：

| ID | 物理结构 | 可学习函数 |
|---|---|---|
| B00 | 纯 DFT/TST | 无 |
| B01 | 直接产率预测 | Ridge |
| B02 | 黑盒对照 | RF/XGBoost |
| B03 | 乘性有效损耗 | Linear |
| B04 | 本征 + 环境调质 | GAM |
| B05 | 本征 + 环境调质 | NAM |
| B06 | 本征 + 环境调质 | MLP |
| B07 | 低秩环境耦合 | Rank 1–2 |

此规模用于连通性、数值稳定性与小规模物理建模验证，**不**得出哪种 ML 算法普遍优越的结论。样本不足时输出辨识不足状态或进一步约化，**不**强行生成分通道归因。

### AM3：激活自主科学发现

**规模**：3–5 个具有已知隐藏机理的独立发现案例（B2 Benchmark）。

\[
\text{残差发现}\rightarrow\text{机理假设}\rightarrow\text{图拓展}\rightarrow\text{定向计算}\rightarrow\text{物理验证}
\]

评估是否真正恢复隐藏化学过程，而非仅通过增加自由参数压低误差。

### AM4：规模化与理论 Benchmark

| 子阶段 | 规模 |
|---|---|
| AM4a | 现有已收集反应表 |
| AM4b | 200–500 个高信息机理体系 |
| AM4c | 约 10,000 条广谱反应 |

正式开展：L4–L1 精度 Benchmark、D1–D5 特征消融、闭合函数 Benchmark、低秩耦合研究、Möbius 交互检验、自主机理发现、控制系数与干预预测。

### 14.5 与路线图里程碑的映射

| 本规范 | 路线图 | 关系 |
|---|---|---|
| AM0 | WP5 §5.3 数值验收 + M4 前置 | AM0 是 M4 放行的必要条件 |
| AM1 | M1 真实最小闭环 | 同一批 10 个反应；AM1 额外要求 Blackboard 事件路由 |
| AM2 | M4 可微物理最小闭环 | AM2 对应 M4 的模型侧；M4 还要求 NEXT-11/12 真实辨识实验 |
| AM3 | M5 限定自主发现 | AM3 是 M5 的 B2 Benchmark 部分 |
| AM4 | M2/M3 + M5 规模化 | AM4a 对应 M3 全表；AM4b/c 对应 M5 扩展 |
| — | M6 Phorbol 前瞻验证 | 本规范不覆盖；见路线图 WP10 |

### 14.6 综合评价指标

| 层级 | 指标 |
|---|---|
| 数据质量 | 原始证据覆盖率、结构正确率、立体化学完整度、八种状态分布 |
| 自动化能力 | 无人工干预完成率、自愈成功率、任务恢复率、缓存命中率 |
| 计算效率 | 每反应核时、跨反应缓存命中率、精度升级成本 |
| 数学正确性 | 守恒、边界、对称性、梯度、数值稳定性 |
| 预测能力 | Yield MAE/RMSE、选择性误差、概率校准 |
| 物理解释性 | 参数辨识率、独立机理验证率、解释等级分布 |
| 自主发现能力 | 隐藏机理恢复率、正确假设比例、发现成本 |
| 复现能力 | REPLAY 一致率、结构复现率、数值容差达标率 |
| 科研贡献 | 新构效关系、定向实验成功率、未知反应外推 |

---

## 15. 冻结设计决策（ADR）

| 编号 | 决策 | 状态 |
|---|---|---|
| ADR-001 | 五 Agent 完全解耦，仅通过黑板通信 | 冻结 |
| ADR-002 | Orchestrator 为纯确定性控制器 | 冻结 |
| ADR-003 | SQLite WAL + 外部内容寻址资产库 | 冻结 |
| ADR-004 | 反应图、方程、特征及模型不可变版本 | 冻结 |
| ADR-005 | RPH-P 拥有反应图与物理方程编译权 | 冻结 |
| ADR-006 | Graph IR → Kinetic IR → Dissipation IR | 冻结 |
| ADR-007 | RPH-C 保持纯本征物理计算定位 | 冻结；**D-1 待裁决** |
| ADR-008 | RPH-F 承担确定性特征计算与候选特征发现 | 冻结 |
| ADR-009 | RPH-M 采用冻结物理算符 + 可替换闭合函数 | 冻结 |
| ADR-010 | 所有微观物理归因携带参数辨识状态 | 冻结 |
| ADR-011 | 五条反向闭环经类型化事件路由 | 冻结 |
| ADR-012 | 探索、预测 Benchmark 与干预验证严格隔离 | 冻结 |
| ADR-013 | Agent 决策缓存支持 REPLAY 模式 | 冻结 |
| ADR-014 | 预算、图版本深度及资源租约由中控统一管理 | 冻结 |
| ADR-015 | 新物理规律经独立验证后方可固化 | 冻结 |
| ADR-016 | PREDICTIVE / EXPLANATORY 双模式，数据集与 Benchmark 分离 | 冻结 |
| ADR-017 | 软剪枝可恢复；被剪枝路径可被 Loop 3 重激活 | 冻结 |
| ADR-018 | 反向闭环创建新图版本，不原地注册 | 冻结 |
| ADR-019 | 三值 `execution_mode`；正式科学运行拒绝非 real 资产 | 冻结；**D-2 待实现** |
| ADR-020 | 包迁移至 `packages/` 延后至契约冻结后 | 冻结 |
| ADR-021 | 并行损耗合并为单 log，序贯损耗相加；每项标注 `aggregation` 与中间体 | 冻结 |
| ADR-022 | 二聚等二级过程不入 K0 常数 \(\xi\)；含二级边的网络 solver ≥ K2 | 冻结 |
| ADR-023 | 控制系数报告必附 \(\sum_r C_r=0\) 守恒检查 | 冻结 |
| ADR-024 | 术语：\(-\log Y\) 称“对数产率损失”，不称“耗散” | 冻结 |
| ADR-025 | 核心图完备性 = 声明搜索范围内的产物身份完整枚举，不含副反应（V5.2） | 冻结 |
| ADR-026 | 同一 ReactionSystem 的 ConditionRun 共享本征图与计算任务（V5.2） | 冻结 |
| ADR-027 | PREDICTIVE 模式枚举来源行未出现产物，`endpoint_basis: enumerated_candidate`（V5.2） | 冻结 |

RPH-P 专属决策 ADR-P-01–21 见 [V5.2 开发方案 §13](RPH_P_V5.2_DEVELOPMENT_PLAN.md)。

---

## 16. 最终科学定位

五模块模拟物理有机化学家的研究过程：

| 研究活动 | 传统化学家 | RPH |
|---|---|---|
| 获取实验现象 | 阅读文献与实验记录 | RPH-E |
| 建立机制假设 | 手画反应机理 | RPH-P |
| 计算物理证据 | 手动 DFT 与构象分析 | RPH-C |
| 识别关键物理变量 | 人工比较电子与位阻 | RPH-F |
| 构建定量理论 | LFER、动力学推导、统计拟合 | RPH-M |
| 发现理论异常 | 人工解释反常实验 | Residual Triage |
| 提出下一轮研究 | 设计新计算与实验 | Agent + Orchestrator |

设当前知识状态

\[
\mathcal K_n=\{\mathcal G_n,\mathcal O_n,\mathcal X_n,\theta_n,\mathcal E_n\}
\]

（反应图、物理算子、物理特征、模型参数、科学证据），则

\[
\widehat{\mathbf Y}_n=\mathcal O_n\big(\mathcal F_{\theta_n}(\mathcal X_n)\big),\qquad
H_n=\mathrm{Agent}(\mathcal K_n,\mathbf r_n),\qquad
\mathcal K_{n+1}=\mathrm{Verify}\big[\mathcal K_n,\mathrm{Compute}(H_n)\big]
\]

RPH 的优化对象不只是 \(\theta\)，而是整个科学知识状态 \(\mathcal K\)：参数学习、特征发现、机理发现、理论升级、实验设计。

普通 Workflow 自动完成已知如何开展的工作；RPH 在确定性科学边界内，自主决定还需要探索哪些尚未知晓的化学过程。

---

## 附 A：本文档的核实范围

| 已核实 [现状] | 核实方式 |
|---|---|
| `JobStore` WAL/幂等/租约/审计 | 阅读 `rph_core/v5/planning/store.py` |
| `synthetic` 资产级布尔、`synthetic_assets` 计数、`dry_run` 标志 | 阅读 `contracts.py`、`runner.py`、`assets.py` |
| `reaction_graph.v1` 哈希排除规则 | 阅读 `contracts.py::GRAPH_HASH_EXCLUDE_KEYS` |
| `v5:` 配置 L4–L1 全部 `acetone/CPCM`、`reference_phase: gas` | 阅读 `config/defaults.yaml` 798–1050 行 |
| `executor` 三值 `dry_run/real/real_skeleton` | 阅读 `runner.py::EXECUTOR_KINDS` |
| F3 `sum_of_step_barriers` | 阅读 `V5_STAGE1_IMPLEMENTATION_CONTRACT.md` §6 |

| 未核实 | 说明 |
|---|---|
| 训练入口是否已拒绝合成资产 | 仅确认字段存在，未追踪全部消费路径 |
| `rph_features`/`rph_ml` 是否已有 import 交叉 | 未运行导入图检查 |
| 真实 QC 执行器当前可用性 | 实现报告称仍为骨架；未在 WSL 验证 |

本文档为架构设计，**未执行端到端测试**。三级 IR、三资源池、五条反向闭环、数据隔离制度、Gate G4–G5 及 ADR-016–020 为本次冻结的设计决策；具体预算与阈值需结合真实工作站与首批数据校准。
