# RPH-P V5.2 开发方案
## 极简反应分类与残差驱动的递归计算架构

**文档性质**：RPH-P 模块开发方案与设计规范，不是实现报告  
**版本**：v0.1（2026-12-02）  
**适用模块**：RPH-P（反应分类、活性偶极体提取、核心竞争图、物理模型编译）  
**上位文档**：[Agentic Architecture Spec](RPH_V5_Agentic_Architecture_Spec.md)（六条铁律、三级 IR、Orchestrator）、[研究路线图](RPH_POST_STAGE1_RESEARCH_ROADMAP.md)（WP2、H1–H6、M1–M6）  
**现状基线**：[V5 实现契约](V5_STAGE1_IMPLEMENTATION_CONTRACT.md) §3.1、[V5 实现报告](V5_STAGE1_IMPLEMENTATION_REPORT.md) §3

> 本文把“RPH-P V5.2：极简反应分类与残差驱动的递归计算”冻结为可开发、可验收的方案。标注 **[现状]** 的内容已对照当前仓库核实；**[拟议]** 为设计决策；**[裁决]** 为本方案对既有规范所做的修改；**[待决]** 需在 Wave 0 裁决。方案原文提到的“V5.1 上一版设计”与“SYS01–17 审计”**不在当前仓库中**，本文将其作为用户提供的输入引用，分类表未经本仓库独立核实。

---

## 0. 核心原则与本文范围

### 0.1 四条原则

| 原则 | 含义 | 对应机制 |
|---|---|---|
| 反应分类最小化 | 只保留具有普遍意义的化学过程分类 | 分类 A–D（§2） |
| 量化计算集中化 | 完整构象/TS/IRC/高精度能量只围绕核心环加成 | `compute_policy`（§5.3） |
| 外围过程描述符化 | 偶极体生成、副反应、产物稳定性用低成本描述符 | Stage 1/3 描述符表（§4） |
| 科学发现递归化 | 不提前穷举机理，由 ML 残差决定研究方向 | 残差归纳 R0–R3（§7） |

### 0.2 核心科学假设

> **我们不需要在计算之前穷尽所有可能的化学机理，而是应该首先构建统一、简洁且具有充分物理意义的反应模型，再利用大规模数据、机器学习残差与递归计算，逐步识别真正重要的化学问题。**

这是对路线图 H1（物理结构增益）与 H3（最小必要物理信息）的具体落实，并新增一条可证伪假设：

**H7 递归充分性**：对于大多数反应体系，L4 级本征描述符 + 共享有效损耗函数即可达到与实验噪声相当的预测精度；只有少数子族需要 R1–R3 递归。

否定标准：若超过预登记比例（建议 ≥30%）的体系在 R0 残差即显著超标且递归无法收敛，则“最小模型优先”策略在该反应域不成立。

### 0.3 与架构规范的关系 [裁决]

V5.2 **不推翻**架构规范的六条铁律与三级 IR，但修改以下 ADR：

| ADR | 原决策 | V5.2 修订 | 理由 |
|---|---|---|---|
| ADR-006 | Graph IR → Kinetic IR → Dissipation IR | **保留三级 IR**，但 Level 1 默认只含核心环加成图；外围过程在 Level 3 以描述符闭合表达 | 三级 IR 正是“物理结构”与“闭合函数”解耦的载体 |
| ADR-017 | 软剪枝可恢复 | **扩展**：被“描述符化”的外围过程同样可被残差触发重新激活为显式图节点 | 递归化的机制保证 |
| ADR-018 | 反向闭环创建新图版本 | **保留**；新增 `REVISION_REQUESTED` 状态（§6.2） | 递归需要显式状态 |
| ADR-021 | 并行损耗合并为单 log | **保留**；Level 0 的 `L_eff` 就是“全部并行 + 序贯损耗的单一有效项” | 与 V5.2 一致 |
| ADR-022 | 二级过程不入 K0 | **保留**；V5.2 Level 0–2 均为有效终态模型，不声称 K0 严格成立 | 见 §8.1 |
| 新增 ADR-025 | — | 核心图完备性 = **声明搜索范围内**的产物身份完整枚举，不含副反应 | 重定义“完备” |
| 新增 ADR-026 | — | 同一 `ReactionSystem` 的不同 `ConditionRun` 共享同一 `CycloadditionGraph` 与本征计算任务 | 条件差异交 RPH-M |
| 新增 ADR-027 | — | PREDICTIVE 模式下核心图枚举**必须**生成来源行未出现的候选产物 | 与现状契约冲突，见 §9.1 |

---

## 1. 科学研究边界

### 1.1 三阶段宏观分类

| Stage | 化学内容 | 计算策略 | RPH-C 投入 |
|---|---|---|---|
| Stage 1 | 活性偶极体生成：直接入场 / 氧化 / 缩合组装 | **描述符化**：生成活性物种结构，不算生成势能面 | 无（L4 基态描述符除外） |
| Stage 2 | 核心 [3+2]：RR / DR / ER、构象系综、TS/IRC/能垒 | **完整量化** | 全部 L4–L1 |
| Stage 3 | 外围耗散与产物稳定性 | **描述符化**：风险描述符 + 有效损耗函数 | 无 |

Stage 1–3 是**宏观化学过程分类**，不是基元反应网络。这与架构规范 §4.3“三阶段是化学语义标签”一致，但 V5.2 更进一步：**默认不为 Stage 1/3 建立任何基元边**。

### 1.2 做 / 不做清单

| 研究内容 | V5.2 默认策略 |
|---|---|
| 活性硝酮结构识别 | **必须完成** |
| 所有合理环加成位点识别 | **必须完成** |
| RR/DR/ER 核心竞争路径枚举 | **必须完成** |
| 核心反应构象采样 | 完整计算 |
| 核心反应 TS/IRC | 完整计算 |
| 核心反应能垒及反应热 | 多保真计算 |
| 偶极体生成过程 TS | **不计算** |
| Lewis 酸显式配位结构及 TS | **不计算** |
| 溶剂参与的完整机理 | **不计算** |
| 氧化还原副反应网络 | 不默认构建 |
| 二聚、重排、热分解 TS | 不默认计算 |
| 产物降解反应路径 | 不默认构建 |
| 外围过程物理描述符 | 低成本提取 |
| 反应条件影响 | 交由 RPH-M |
| 特殊异常机理 | 后续科学研究，不阻塞主流程 |

**Lewis 酸示例**：不再因为加入 MgBr₂ 就建立新的配位反应图。同一底物、同一活性偶极体、同一环加成过程，在不同条件下**共享同一个本征反应图**。条件导致的产率/选择性变化由 RPH-M 环境残差建模。若某条件系统性地破坏泛化，该现象本身成为新科学问题（Loop 3/4 触发），而非第一代必须解决的问题。

---

## 2. 极简反应分类体系

四个相互独立的分类维度。**模板可以复杂，分类必须简单。**

### 2.1 Classification A：活性偶极体生成方式 `generation_mode`

| 值 | 化学含义 | RPH-P 任务 | 生成模块 |
|---|---|---|---|
| `DIRECT` | 预制偶极体直接参与环加成 | 识别活性结构 | 关闭（`L_gen ≡ 0`） |
| `OXIDATION` | 氧化产生偶极体 | 构造候选活性偶极体 | 共享 `f_{θ,gen}` |
| `CONDENSATION` | 缩合或其他非氧化型组装（广义 Condensation / Assembly） | 构造候选活性偶极体 | 共享 `f_{θ,gen}` |

`CONDENSATION` 的工程定义覆盖：醛缩合、肟对环氧亲核开环、硝基还原后缩合等。底层可有多个 SMARTS 转换模板，但模板**只用于结构转换，不是独立动力学类别**。

**归属层级 [裁决，见 §12 P-D-1]**：`generation_mode` 属于 **ConditionRun**（同一 ReactionSystem 在不同条件可直接入场或原位生成）。ReactionSystem 只记录活性偶极体身份。

**多步生成归类 [裁决]**：氧化缩合一锅法（胺 + 醛 + 氧化剂）既是 CONDENSATION 又是 OXIDATION。V5.2 不增设第四类，规则为：**按活性偶极体形成的那一步归类**（缩合步成 C=N 则为 CONDENSATION；若氧化步才是成偶极体步则为 OXIDATION）。多步生成不建多步动力学；\(\eta_{\mathrm{gen}}\) 为总有效生成效率。

**`generation_mode` 的使用限制 [裁决]**：仅作**门控**（DIRECT 时 \(\mathcal L_{\mathrm{gen}}\) 结构性置零）与 \(f_{\theta,\mathrm{gen}}\) 的等价类截距。**禁止**进入 \(f_{\theta,\mathrm{env}}\) 或 \(f_{\theta,\mathrm{loss}}\)——否则成为条件身份编码，学到"类别→选择性"的无机理捷径。若作特征使用，须报告类内可辨识性。

**DIRECT 类的二聚**：二级过程，\(\xi\) 非常数，Level 0 的 \(\mathcal L_{\mathrm{eff}}\) 含 \(\log\sum_l k_l\) 输入即可表达；若需分解，启用 K2（架构规范 §8.3）。

**17 个体系的工程分类**（用户提供，未经本仓库独立核实）：

| 类别 | 数量 | 体系 |
|---|---|---|
| DIRECT | 11 | SYS01、03、05、06、07、08、09、10、13、16、17 |
| OXIDATION | 2 | SYS02、15 |
| CONDENSATION | 4 | SYS04、11、12、14 |

SYS08 结构异常仍需核查，不因重新分类解除阻断。

### 2.2 Classification B：环加成基本类型

| 字段 | 可选值 | 第一阶段 |
|---|---|---|
| `reaction_family` | `CYCLOADDITION_3_2` | 仅此 |
| `dipole_family` | `NITRONE`、`NITRILE_OXIDE`、`AZIDE`、`YLIDE` | 仅 `NITRONE` |
| `molecularity` | `INTRAMOLECULAR` / `INTERMOLECULAR` | 两者 |

扩展其他偶极体只需补充成断键模板与局部描述符，不改调度架构。

### 2.3 Classification C：核心竞争路径

**分层定义 [裁决]**（取代简单三元组笛卡尔积）：

```text
ReactantState(α)  ×  Approach(face, endo/exo)  →  TS  →  Product(Site, Regio, Stereo)
   构象/E-Z             进攻几何                   ↑           ↑
   由 L4 得到            由 P3 枚举              Stereo 由产物结构推导，不是输入
```

| 层 | 内容 | 来源 | 归属 |
|---|---|---|---|
| ReactantState | 反应物构象，**含硝酮 C=N E/Z（s-cis/s-trans）** | L4 构象搜索 | 属于 \(w_\alpha\)（§5.2），**不是路径属性** |
| Approach | 面（α/β）、endo/exo | P3 枚举 | 路径属性 |
| Product | Site、Regio、Stereo | 产物结构推导 | 路径身份 |

**Pathway 的唯一性**由产物立体异构体身份（canonical isomeric SMILES + 电荷）决定。一个 Pathway 可对应多个 (ReactantState × Approach) 组合，即多个 TS 构象 \(\mathcal T_j\)（§5.1）。

**对映体**：无手性介质中 (R,R)/(S,S) 来自镜像 TS，二者为同一 Pathway 的两个 TS；若三元组无手性/面元素，er 无定义。有手性介质时须在 Approach 中引入 `chiral_face` 并在 Product 中区分对映体。

**E/Z 的归属 [裁决]**：硝酮 E/Z 是**反应物构象**，归 \(w_\alpha\)。若条件允许 E↔Z 异构且互变慢于反应，须在图中建前平衡边（K1/K3），不是路径属性。同步 [3+2] 立体专一，E/Z 决定产物顺反，不是独立路径维。

**endo/exo 与 α/β 的重合**：环内双键或位阻面情形下二者重合，枚举结果取子集，不强制笛卡尔积完备。

**有效 Pathway 集合** = 声明搜索范围内所有可达产物身份的集合；`coverage_status` 记录枚举是否完成。

### 2.4 Classification D：计算信息等级 L4–L1

| 等级 | 核心用途 | 默认用于 |
|---|---|---|
| L4 | 基态结构、电子性质、构象描述 | 所有体系的 R0 基线 |
| L3 | 核心环加成 TS/IRC（快速） | R1 递归 |
| L2 | 高质量驻点几何与热力学 | R2 递归 |
| L1 | 高精度能量校正 | R2/R3 递归 |

Stage 1 和 Stage 3 **默认止步于 L4 描述符**。Stage 2 按残差需求递归升级。

---

## 3. 科学对象与状态设计

### 3.1 四个核心科学对象 [拟议]

| 对象 | 核心内容 | 下游 | 对应现状 |
|---|---|---|---|
| `ReactionSystem` | 底物、活性偶极体、分类 A–B | 定义本征化学体系 | `reaction_graph.v1` 的 species + template |
| `ConditionRun` | 试剂、溶剂、时间、浓度、温度、实验结果 | RPH-F/M 条件建模 | `observations.v1`（T 所有） |
| `CycloadditionGraph` | 所有核心 RR/DR 竞争路径（Site×Regio×Stereo） | RPH-C 计算 | `reaction_graph.v1` 的 pathways + steps |
| `PhysicalModelSpec` | 本征竞争及外围有效损耗方程 | RPH-F/M 建模 | 无（新增，对应 DissipationEquationSpec 子集） |

**不再区分**核心图与完整耗散图。反应图完备性的定义见 ADR-025。

### 3.2 五个工作流状态 + 三个异常状态

```text
NORMALIZED ──→ DIPOLE_READY ──→ GRAPH_READY ──┬──→ DISPATCHED ──→ [C 资产回填] ──→ ASSEMBLED
                                              └──→ COMPILED ───────────────────────┘
异常：BLOCKED | REVIEW_REQUIRED | REVISION_REQUESTED
```

| 状态 | 进入条件 | 出口 | 可重入 |
|---|---|---|---|
| `NORMALIZED` | 结构、条件、观测量已整理（G0 通过） | 分类完成 → DIPOLE_READY | 是（新 revision） |
| `DIPOLE_READY` | 三分类完成，候选偶极体构建 | G1 通过 → GRAPH_READY | 是 |
| `GRAPH_READY` | 核心竞争图枚举完成，成断键/立体化学审核通过 | 并行触发 DISPATCHED 与 COMPILED | 是（REVISION 后） |
| `DISPATCHED` | 计算工单已派发给 RPH-C | C 资产回填 → ASSEMBLED | 是（L 等级升级时重新派发） |
| `COMPILED` | PhysicalModelSpec（**符号化**）已交付 RPH-F/M | — | **是**：QC 等级升级后须重新编译 |
| `ASSEMBLED` | **join 状态**：C 资产到达且 PhysicalModelSpec 就绪，RPH-M 可训练 | Loop 3/4 → REVISION_REQUESTED | — |
| `BLOCKED` | 结构错误或关键化学信息不足 | 人工修复 → NORMALIZED（新 revision） | — |
| `REVIEW_REQUIRED` | 确定性规则无法识别结构 | 见下表 | — |
| `REVISION_REQUESTED` | Loop 3/4 要求新增路径或升级 L 等级 | 新 revision → GRAPH_READY | — |

**COMPILED 的符号性 [裁决]**：`PhysicalModelSpec` 只声明方程**结构**与特征**槽位**，不含计算结果数值。RPH-M 在 `ASSEMBLED` 前可编译计算图，**不得训练**。`ASSEMBLED` 恢复架构规范 `C_BASE_READY` 的"最低必要计算"门。

**REVIEW_REQUIRED 的出口 [裁决]**：

| 出口 | 条件 | actor |
|---|---|---|
| 确认 → 回到触发前状态 | DSH/人工确认候选正确 | 人（Review Workbench） |
| 纠正 → NORMALIZED 新版本 | 发现结构错误 | 人 |
| 不可解决 → BLOCKED | 关键手性/拓扑无法确定 | 人 |
| **延迟通过** → 继续并带 `assumed_stereo` 标志 | 缺失手性不阻塞本征计算（如远处手性中心） | 确定性规则 + 人工事后审 |

延迟通过的记录**不得**参与依赖该手性的选择性评价。

**两种"升级"的分离 [裁决]**：

| 升级类型 | 触发 | 失效范围 | 状态流转 |
|---|---|---|---|
| QC 理论等级 L4→L3→L2→L1 | 同一边的精度不足 | **反应级**：仅该 ReactionSystem | 同 revision，`DISPATCHED` 重入，数值落地后 `COMPILED` 重入 |
| 模型 Level 0→1→2 | 数据集/反应族级残差 | **数据集级**：所有 ReactionSystem | RPH-M 的 Model 状态机，RPH-P 不涉及 |

**计算状态归属**：成功/失败/L 等级属于 RPH-C 的 `calc_artifacts`，RPH-P 不重复维护。`DISPATCHED` 的失败/降级（RETRYABLE / PERMANENT / 理论等级降级）由 Orchestrator 按 C 的回报处理，P 只接收 `DiscoveryEvent`。

### 3.3 三道 Gate

| Gate | 检查内容 | 失败去向 |
|---|---|---|
| G0 Data | 分子式、价态、数据合法性、未定义手性 | BLOCKED |
| G1 Chemistry | 活性偶极体、成断键、原子映射、立体化学 | REVIEW_REQUIRED |
| G2 Physics | 核心竞争路径覆盖（声明范围内）、物理方程与计算工单一致性 | BLOCKED（契约错误）或 REVIEW_REQUIRED（化学歧义） |

G0–G2 只确认执行条件。**不**根据试剂、温度、Lewis 酸配位可能性增加化学审核门。

---

## 4. 外围过程的极简描述符

### 4.1 Stage 1：活性偶极体生成

| 类别 | 候选物理特征 | 来源 |
|---|---|---|
| 生成方式 | `generation_mode` 三值 | ReactionSystem |
| 电子性质 | HOMO、LUMO、局部电荷 | L4 |
| 局部反应性 | 活化位点键级、局部 Fukui | L4（Fukui 为 R1 按需） |
| 空间性质 | 活化位点位阻 | L4 |
| 环境性质 | 氧化还原电位、酸碱性、试剂当量 | 条件库 |

共享可学习函数（仅作 \(f_{\theta,\mathrm{gen}}\) 的等价类截距，见 §2.1）：

\[
\eta_{\mathrm{gen}}=f_{\theta,\mathrm{gen}}(x,z)\in(0,1]
\]

`DIRECT` 类别 **结构性门控** \(\mathcal L_{\mathrm{gen}}\equiv0\)（掩码，非学习）；其活性偶极体的非生产性消耗属于 D 上的并行损耗，归 \(\mathcal L_{\mathrm{eff}}\)，与 \(\mathcal L_{\mathrm{gen}}\) 无关。

### 4.2 Stage 2：核心环加成（唯一高完整度计算）

| 层级 | 特征 | L 等级 |
|---|---|---|
| D1 | FMO 及轨道能量差 | L4 |
| D2 | 电荷、Wiberg 键级 | L4 |
| D3 | 构象分布、预组织、空间位阻 | L4 |
| D4 | TS 几何、成键异步性、虚频 | L3+ |
| D5 | 活化自由能、反应热、竞争路径相对能垒 | L3+ |

每个合理竞争产物 \(P_j\) 对应路径集合 \(\mathcal T_j\)，有效路径速率为 TS 构象加权和（§5.1–5.2）。因显式枚举全部 TS 构象，**不另设简并度 \(g_j\)**。

### 4.3 Stage 3：外围损耗

| 风险类别 | 低成本描述符 | L 等级 |
|---|---|---|
| 活性物种稳定性 | 轨道能量、电荷分布、局部键级 | L4 |
| 分子间竞争 | 浓度、反应位点暴露程度 | 条件 + L4 |
| 热稳定性 | 温度、时间、关键键性质 | 条件 + L4 |
| 氧化还原敏感性 | 电子结构及试剂氧化还原性质 | L4 + 条件库 |
| 产物稳定性 | 产物电子结构及空间性质 | L4 |

**特征引入原则**：第一代只提取已有 L4 计算结果中低成本获得的描述符；Fukui、BDE、ASM 等由残差分析决定是否引入。**不是先提取所有特征再让 ML 选择，而是先提取最基础的，再根据模型不足逐步增加。**

---

## 5. 简化后的数学物理模型

### 5.1 算符一：本征反应速率映射

\[
k_{j,\alpha}^{\mathrm{int}}=\kappa\,\frac{k_BT}{h}\exp\!\Big(-\frac{\Delta G_{j,\alpha}^{\ddagger,\mathrm{int}}}{RT}\Big),\qquad
k_j^{\mathrm{int}}=\sum_{\alpha\in\mathcal T_j}w_\alpha k_{j,\alpha}^{\mathrm{int}}
\]

**定义与约定 [裁决]**：

- \(\mathcal T_j\)：路径 \(j\) 的**全部**显式 TS 构象（含镜像）。因显式枚举，**不再另设简并度 \(g_j\)（\(g_j\equiv1\)）**。"显式枚举"与"简并度计数"互斥，不得同时使用。
- \(\kappa\)：传输系数，默认所有路径**相等**。此时 \(\kappa\) 与 \(k_BT/h\) 在 \(p_j\) 中消去；仅绝对速率（\(\mathcal L_{\mathrm{eff}}\) 需要）用到 \(k_BT/h\)。按路径区分 \(\kappa_j\) 需外部证据，且与 \(\Delta G^\ddagger\) 不可辨识。
- \(\Delta G_{j,\alpha}^{\ddagger,\mathrm{int}}\)：TS 构象 \(\alpha\) 相对**系综共同参考**（分子间为 \(\sum\nu_i G(R_i)\)，分子内为活性偶极体最低构象）的自由能。
- **分子间反应**：\(k^{(2)}\) 单位 M⁻¹s⁻¹，进入 \(p_j\) 前须乘以限制试剂浓度化为拟一级：

\[
k_j^{(1),\mathrm{eff}}=k_j^{(2),\mathrm{eff}}\cdot[\text{limiting reagent}]
\]

不同分子性的路径（单分子分解 vs 双分子二聚）归一到同一 \(p_j\) 的前提是**同一中间体、共同反应物库**，且 \([\text{B}]_{\mathrm{eff}}\) 恒定。否则不得进入同一归一化。

### 5.2 构象权重 \(w_\alpha\) 与动力学区制

\[
w_\alpha=\frac{e^{-G_\alpha/RT}}{\sum_{\beta}e^{-G_\beta/RT}}
\]

\(G_\alpha\) 为**反应物**构象自由能，参考零点为系综最低构象。此时 \(\Delta G_{j,\alpha}^{\ddagger}\) 须是相对构象 \(\alpha\) 的局域能垒。

**Curtin–Hammett 区制**：当构象互变 \(k_{\mathrm{interconv}}\gg k_{\mathrm{react}}\) 时，\(w_\alpha\) 为平衡布居，且 \(p_j/p_l=\exp[-(G_{\mathrm{TS},j}-G_{\mathrm{TS},l})/RT]\) 与基态布居无关——"Boltzmann 加权"与"C–H 成立"是同一假设的两种写法。**V5.2 采用 C–H 写法**：若 C–H 成立，直接用 TS 自由能差算 \(p_j\)，无需显式 \(\sum_\alpha w_\alpha\)。

**非 C–H 区制**：\(k_{\mathrm{interconv}}\lesssim k_{\mathrm{react}}\) 时 \(w_\alpha(t)\) 不守恒，有效速率时变；完全转化时产物比趋向 \(\sum_\alpha w_\alpha\cdot(k_{j,\alpha}/\sum_l k_{l,\alpha})\)，而非 C–H 比。此时须用 K1/K3 完整动力学，**不得**用 Level 0–2。

**本征性约束**：\(w_\alpha\) 在溶液中依赖 \(T\) 与溶剂。V5.2 规定 \(k_j^{\mathrm{int}}\) 使用**气相**构象自由能；溶剂对反应物布居的影响归入 \(\delta G_j\)，但其语义是"反应物态效应"而非"TS 垒移"——RPH-F 须为 \(f_{\theta,\mathrm{env}}\) 提供反应物级描述符 \(x_j^{\mathrm{reactant}}\) 与 TS 级描述符 \(x_j^{\mathrm{TS}}\)，并在 FeatureSpec 中区分。

### 5.3 算符二：环境调质与路径竞争

\[
\delta G_j=f_{\theta,\mathrm{env}}(x_j^{\mathrm{TS}},x_j^{\mathrm{reactant}},z),\qquad
k_j^{\mathrm{eff}}=k_j^{\mathrm{int}}e^{-\delta G_j/RT},\qquad
p_j=\frac{k_j^{\mathrm{eff}}}{\sum_l k_l^{\mathrm{eff}}}
\]

**约束 [裁决]**：

| 约束 | 规定 | 理由 |
|---|---|---|
| 符号 | \(\delta G_j>0\) 为升垒 | 写死 |
| 单位与 \(T\) | \(f_{\theta,\mathrm{env}}\) 输出 kcal/mol，\(T\) 来自 ConditionRun；**\(f_{\theta,\mathrm{env}}\) 不得以 \(T\) 为输入** | 否则可学 \(f\propto T\) 抵消 \(1/RT\) |
| 熵 | \(\delta G\) 视为 \(T\)-无关常数（假设 \(\delta S=0\)）；单温度训练不得外推 \(T\) | 显式声明 |
| 规范固定 | \(\sum_j\delta G_j=0\)（每中间体一个加法常数消去） | 否则与 \(\mathcal L_{\mathrm{eff}}\) 等价 |
| 参数共享 | 单一共享函数 + 低秩结构 \(a(z)+\sum_\ell u_\ell(x_j)v_\ell(z)\)，秩 \(R\) 显式声明 | 避免每路径独立参数（永远欠定一维） |
| 输入隔离 | \(z\) 禁止含浓度、时间、温度（浓度经质量作用，温度经 \(1/RT\)） | 防止捷径 |
| 冻结 | Level 1 中 \(\Delta G^{\ddagger,\mathrm{int}}\) **冻结**，仅由配对 QC（M-A）更新 | 否则 \(\Delta G^{\ddagger,\mathrm{int}}_j+\delta G_j\) 不可分 |

解释的是**有效环境调质规律**，不提前断言微观配位机制。

### 5.4 算符三：总有效损耗

\[
\mathcal L_{\mathrm{eff}}=\operatorname{softplus}\big[\xi_{\mathrm{eff}}\big],\qquad
\xi_{\mathrm{eff}}=f_{\theta,\mathrm{loss}}(x,z,\log\textstyle\sum_l k_l^{\mathrm{eff}}),\qquad
Y_j=p_j\,e^{-\mathcal L_{\mathrm{eff}}}
\]

**softplus 的地位 [裁决]**：在 K0 严格成立时，\(\xi=\log(d/\sum_l k_l)\) 是物理恒等式。V5.2 Level 0 中 \(\sum_l k_l^{\mathrm{eff}}\) 在 R0 级不可得（无 TS），此时 softplus **仅为正值链接函数**，不得称"物理"。R1+ 有 \(k_l^{\mathrm{eff}}\) 后，\(\log\sum_l k_l^{\mathrm{eff}}\) 作为输入进入 \(f_{\theta,\mathrm{loss}}\)，使"所有生产垒升高 ⇒ 单分子分解占比上升"可表达。

**必须含 \(\sum_l k_l^{\mathrm{eff}}\)**：活性偶极体的非生产性消耗（二聚、分解）与环化**并行竞争**，损耗取决于 \(\sum_l k_l\)，而非仅 \(x,z\)。不含此输入的 \(f_{\theta,\mathrm{loss}}\) 无法表达"DIRECT 类偶极体仍可能非生产性消耗"。

**产物特异损耗 [裁决]**：Level 0 中 \(\mathcal L_{\mathrm{eff}}\) 不依赖 \(j\)，\(\sum_j Y_j=e^{-\mathcal L_{\mathrm{eff}}}\le1\)。产物降解、异构体稳定性、分离回收 \(q_j\) 因产物而异，但 \(Y_j=p_j e^{-\mathcal L_j}\) 对两产物是 2 观测 3 未知，**不可辨识**。Level 2 扩展为 \(j\)-特异须有转化率/RSM/副产物等补充观测。

**产率口径**：\(Y_j=p_j e^{-\mathcal L_{\mathrm{eff}}}\) 是反应器内化学产率；实验标签若为分离产率，\(\mathcal L_{\mathrm{eff}}\) 自动吸收 \(q_j\)（对应路线图 CF-Q），残差混入回收损失。G2 校验标签类型不混合。

### 5.5 物理模型复杂度的递归演化

| Level | 模型 | 嵌套关系 | 启用条件 |
|---|---|---|---|
| 0 | \(Y_j=p_j^{\mathrm{int}}e^{-\mathcal L_{\mathrm{eff}}}\)，\(p_j\) 由 D1–D3 直接学习 | 基线 | 默认 |
| 1 | \(Y_j=p_j^{\mathrm{int+env}}e^{-\mathcal L_{\mathrm{eff}}}\)，\(\Delta G^{\ddagger,\mathrm{int}}\) 冻结 | \(\delta G_j\equiv\text{const}\) 时退化为 L0（非 \(\equiv0\)） | 留条件折 OOF 增益显著 |
| 2a | \(\mathcal L_{\mathrm{eff}}\to\mathcal L_{\mathrm{eff}}(x,z,j)\) 产物特异 | \(j\)-依赖项 \(\equiv0\) 时退化 | 有产物特异稳定性观测 |
| 2b | \(\mathcal L_{\mathrm{eff}}=\mathcal L_{\mathrm{gen}}+\mathcal L_{\mathrm{periph}}\) **仅当二者序贯** | 见下 | 有独立转化率/RSM 数据 |
| 3 | 新物理规律 | — | 系统性残差驱动 |

**Level 2b 的加法合法性 [裁决]**：\(\mathcal L_{\mathrm{gen}}\) 作用于**前体 P**（序贯：P→D 的转化损耗），\(\mathcal L_{\mathrm{periph}}\) 作用于**活性偶极体 D**（与环化并行）。二者作用于不同物种、不同阶段，故可加。若某损耗与 \(\mathcal L_{\mathrm{gen}}\) 同样作用于 P 且并行，须先合并为单 log（ADR-021）。Equation Spec 中每项标注 `aggregation` 与 `intermediate`。

**嵌套性检查**：L0 ⊂ L1 在函数类上成立（\(\theta\) 使 \(\delta G_j\) 常数）；L1 ⊂ L2b **不严格**（softplus > 0，\(\mathcal L_{\mathrm{gen}}\to0\) 只能渐近），边界检验不服从 χ²，须用参数自助法；L0/L1 须用同一似然、同一数据配对比较。

**Level 0–2 均为有效终态模型**，不等价于严格动力学解。具有时间序列/浓度数据时启用完整 K1–K3 动力学（架构规范 §8.3）。第一代不承担此复杂度。

---

## 6. RPH-P Agent 工作流

### 6.1 四步流水线

```text
RPH-E ─→ P1 分类 ─→ P2 活性偶极体提取 ─→ P3 核心竞争图枚举 ─→ P4 计算/物理模型编译 ─→ RPH-C / RPH-F / RPH-M
          (DIRECT/OXIDATION/   (确定性 SMARTS +        (Site × Regio ×       (ComputeIntent +
           CONDENSATION)        必要 DSH 消歧)           Stereo)               PhysicalModelSpec)
```

| 步 | 职责 | 确定性/钩子 | 输出状态 |
|---|---|---|---|
| P1 | 读 `VerifiedReactionRecord`，赋 Classification A–B | 确定性规则优先；`generation_mode` 歧义时钩子 | NORMALIZED → DIPOLE_READY |
| P2 | 生成活性偶极体结构（`OXIDATION`/`CONDENSATION` 用 SMARTS 模板） | 确定性模板；模板无法识别时 `resolve_dipole` | DIPOLE_READY |
| P3 | 枚举 Site × Regio × Approach，生成候选产物，由产物推导 Stereo，原子映射，成断键 | 确定性；拓扑/手性歧义时 `resolve_pathway` | GRAPH_READY |
| P4 | 生成 `ComputeIntent`（给 C）与 `PhysicalModelSpec`（给 F/M，符号化） | 确定性 | DISPATCHED ∥ COMPILED → ASSEMBLED |

### 6.2 DSH Agent 的三个科学能力

| Skill | 所属 | 触发 | 输出 |
|---|---|---|---|
| `resolve_dipole` | RPH-P | 确定性模板无法识别活性偶极体 | 候选结构 + 置信度 + 证据引用 |
| `resolve_pathway` | RPH-P | 核心拓扑或手性匹配歧义 | 候选路径 + 理由码 |
| `diagnose_residual` | RPH-M（经 Orchestrator 路由至 P/C/F） | 系统性残差 | `ResidualTriageTicket` |

正常情况下确定性程序应完成绝大部分分类与构图。Agent 不针对每个氧化剂、Lewis 酸或添加剂做机理推理。

---

## 7. 残差驱动的递归计算

### 7.1 研究模式转变

\[
\text{传统：提出机理}\to\text{完整计算}\to\text{解释实验}
\]
\[
\boxed{\text{RPH：最小物理模型}\to\text{规模化学习}\to\text{残差分析}\to\text{定向递归计算}}
\]

RPH 不只是反应计算流水线，而是**递归确定最小必要物理信息的研究系统**。

### 7.2 残差的四级归纳

| 层级 | 当前信息 | 残差过大时的操作 | 新增 L 等级 |
|---|---|---|---|
| R0 | L4 电子结构描述符 | 增加构象与空间信息（D3） | L4 |
| R1 | 电子结构 + 构象 | 增加核心 TS/IRC（D4） | L3 |
| R2 | 核心 TS/IRC + 能垒 | 提升量化精度及系综覆盖（D5） | L2/L1 |
| R3 | 高精度核心机理 | 标记为环境/外围机制待研究 | 不升级 |

**所有递归计算仍围绕核心环加成**。R3 时若高精度核心路径仍无法解释异常，系统将其标记为待研究的环境或外围机制，**不**默认启动显式配位、氧化还原及副反应势能面。

### 7.3 研究系统性残差而非逐个异常点

Agent 自动识别在哪些结构、反应类别、物理坐标和条件空间内出现稳定残差：

\[
\mathbb E[r\mid\mathrm{ReactionFamily}],\quad
\mathbb E[r\mid\mathrm{ConditionClass}],\quad
\mathbb E[r\mid\mathrm{StructuralMotif}]
\]

残差必须来自**折外预测**，排除数据错误与训练集泄漏。单个异常反应产生一个机理假设；**大量反应中稳定存在的异常模式才更有机会产生新的物理有机化学规律**。

三类典型子族（假设性示意）：

| 子族 | L4 | L3 | L2 | L1 | 结论 |
|---|---|---|---|---|---|
| 普通分子内 | 低 | 低 | 低 | 低 | 低成本描述符已充分 |
| 复杂立体竞争 | 高 | 中 | 低 | 低 | TS 与高精度能垒有价值 |
| 特殊环境调控 | 高 | 高 | 高 | 高 | 提高本征精度无法消除 → 研究环境描述 |

### 7.4 递归决策函数

\[
a_n^*=\arg\max_{a\in\mathcal A}\frac{\widehat{\mathrm{VoI}}(a)}{C(a)+\epsilon}
\]

- \(\mathcal A\)：候选动作集，由**确定性规则生成**（见下），不由公式生成
- \(\widehat{\mathrm{VoI}}(a)\)：**决策价值**——预期减少的错误决策损失，而非纯信息增益。对不影响任何决策的参数求信息，即使信息增益大也无价值（与架构规范 §9.6 一致，**不**采用原方案的 \(\Delta I\)）
- \(C(a)\)：计算成本，单位统一为核时；\(\epsilon\ll\) 典型成本（避免 \(C=0\) 的缓存动作除零，也避免小成本动作被无限放大）
- 批量任务取**边际增益/成本**；平局按稳定排序（task_id 字典序）

**第一代候选动作生成规则（确定性）**：

| 残差模式 | 候选动作 |
|---|---|
| 子族 R0 OOF 残差 > 阈值且 D3 缺失 | 增加 L4 构象/位阻描述符 |
| 子族 R1 残差 > 阈值 | 该子族全部 ReactionSystem 的 L3 TS/IRC |
| 子族 R2 残差 > 阈值 | 关键竞争路径 L2/L1 |
| 子族 R3 残差 > 阈值 | 标记 `REQUIRES_EXPERIMENT`，不升级 QC |
| 单体系残差且 C 返回 IRC 异常 | `REVISION_REQUESTED` |

**QC 等级升级**（反应级）与**模型 Level 升级**（数据集级）是不同动作，不得混淆（§3.2）。

---

## 8. 数学定义汇总与适用条件

### 8.1 Level 0–2 的适用边界

| 性质 | 成立条件 | 失效处理 |
|---|---|---|
| \(\sum_j Y_j=e^{-\mathcal L_{\mathrm{eff}}}\le1\) | `L_eff` 不依赖 \(j\) | Level 2a 扩展为 \(j\)-特异，需补充观测 |
| \(p_j\) 归一化 | 所有路径同分子性或已化拟一级；同一中间体、共同反应物库 | G2 校验 reaction_order；否则 K1/K3 |
| `L_eff` ≥ 0 | softplus 保证 | — |
| `L_eff` 表达非生产性消耗 | 输入含 \(\log\sum_l k_l^{\mathrm{eff}}\) | R0 级无 TS 时退化为纯链接函数，不得称物理 |
| `L_gen ≡ 0` for DIRECT | **结构性门控**（掩码），非学习 | softplus 学不到 0 |
| 无重复计数环境效应 | \(\sum_j\delta G_j=0\) 规范 + \(\Delta G^{\ddagger,\mathrm{int}}\) 冻结 + `f_env` 与 `f_loss` 输出不同物理量 | G2 校验 |
| `L_gen + L_periph` 可加 | 二者作用于**不同物种**（P 与 D）且序贯 | 同物种并行须合并单 log（ADR-021） |

**与 K0 的关系**：Level 0–2 是**有效终态模型**，不声称架构规范 §8.3 K0 的"恒定有效速率、不可逆串联"严格成立。`L_eff` 是对全部未解析过程的有效集总，其物理意义是"观测到的总产率损失"，而非某一基元步骤的速率比。

### 8.2 动力学区制选择

| 区制 | 条件 | \(p_j\) 计算方式 | V5.2 Level |
|---|---|---|---|
| Curtin–Hammett | \(k_{\mathrm{interconv}}\gg k_{\mathrm{react}}\) | TS 自由能差直接算 | Level 1+（R1 级起） |
| 独立构象反应 | \(k_{\mathrm{interconv}}\ll k_{\mathrm{react}}\) | 完全转化时 \(\sum_\alpha w_\alpha(k_{j,\alpha}/\sum_l k_{l,\alpha})\) | K1/K3，**不用** Level 0–2 |
| 中间区 | 二者可比 | 时变 ODE | K3 |
| 无 TS | R0 级 | D1–D3 描述符直接学习 \(p_j\) | Level 0（`intrinsic_operator: DESCRIPTOR_TO_P`） |

G2 须为每个 ReactionSystem 声明所属区制；无法判定时默认 C–H 并标注 `regime_assumption: CURTIN_HAMMETT`。

### 8.3 分子间反应的量纲统一

分子间 \(k^{(2)}\) 单位 M⁻¹s⁻¹。进入 \(p_j=k^{\mathrm{eff}}_j/\sum_l k^{\mathrm{eff}}_l\) 前：

\[
k_j^{(1),\mathrm{eff}}=k_j^{(2),\mathrm{eff}}\cdot[\text{limiting reagent}]
\]

否则不同反应级数的路径无法归一化。G2 必须校验：所有进入同一 \(p_j\) 归一化的路径具有相同反应级数，或已显式转换为拟一级。\([\text{limiting reagent}]\) 第一代取初始浓度（待决 P-D-4），标注为有效近似。

### 8.4 Level 嵌套性检查

| 嵌套 | 条件 | 测试方法 |
|---|---|---|
| L0 ⊂ L1 | \(\exists\theta_{\mathrm{env}}:\delta G_j\equiv\text{const}\)（常数在 \(p_j\) 中消去） | 同数据配对 OOF；\(\Delta G^{\ddagger,\mathrm{int}}\) 冻结 |
| L1 ⊂ L2a | \(j\)-依赖项 \(\equiv0\) | 同上 |
| L1 ⊂ L2b | \(\mathcal L_{\mathrm{gen}}\to0\) 仅渐近 | **不**用 likelihood-ratio；参数自助法 |

L0/L1/L2 须用同一似然、同一数据、同一折配对比较。

---

## 9. 数据契约

### 9.1 与现状契约的关系 [现状 → 拟议]

**关键冲突**：[现状] `compile.py::_match_candidate_product` 要求 pathway 产物**必须是来源行的显式产物**（`pending_branches` 机制，防止 dr 值确认分支）。V5.2 PREDICTIVE 模式需要枚举**来源行未出现**的候选产物。

**裁决**：

| 模式 | 产物来源 | `endpoint_basis` | 用途 |
|---|---|---|---|
| EXPLANATORY（现状保留） | 仅来源行显式产物 | `explicit_product` | 事后解释、覆盖检查 |
| PREDICTIVE（V5.2 新增） | Site×Regio×Stereo 枚举生成 | `enumerated_candidate` | 预测 Benchmark、sealed test |

`endpoint_basis` 枚举扩展为 `{explicit_product, enumerated_candidate}`。`enumerated_candidate` 路径必须携带 `search_scope_hash`，且**不得**与来源行产物比对后选择性保留（否则泄漏，违反 ADR-016 G5）。

### 9.2 `rph-p/5.2` 契约 [拟议]

```yaml
schema_version: "rph-p/5.2"
system_id: SYS09
revision: 1
execution_mode: PREDICTIVE              # PREDICTIVE | EXPLANATORY

classification:
  reaction_family: CYCLOADDITION_3_2
  dipole_family: NITRONE
  generation_mode: DIRECT                # 属于 ConditionRun；此处为默认值
  molecularity: INTRAMOLECULAR
  kinetic_regime: CURTIN_HAMMETT         # CURTIN_HAMMETT | INDEPENDENT_CONFORMER | TRANSIENT_ODE
  regime_assumption: CURTIN_HAMMETT      # 无法判定时的假设，G2 校验

species:
  precursor_refs: []
  active_dipole_refs: [D1]
  # 正式实现携带：smiles / mapped_smiles / charge / multiplicity / identity_hash / origin

cycloaddition_graph:
  search_scope_hash: "sha256:..."        # Site/Regio/Stereo 枚举规则版本哈希
  coverage_status: ENUMERATED            # ENUMERATED | PARTIAL | UNEXPLORED
  pathways:
    - pathway_id: PATH_01
      dipole_ref: D1
      site_id: SITE_01
      regio_id: A
      stereo_id: S1                      # 由产物结构推导
      approach: {face: alpha, endo_exo: endo}   # 路径属性
      product_ref: P1
      endpoint_basis: enumerated_candidate
      reaction_order: 1                  # 进入同一 p_j 归一化的前提
      ts_refs: []                        # 由 RPH-C 回填；含镜像 TS，g_j ≡ 1
    - pathway_id: PATH_02
      dipole_ref: D1
      site_id: SITE_01
      regio_id: B
      stereo_id: S1
      product_ref: P2
      endpoint_basis: enumerated_candidate
      reaction_order: 1
  # 正式实现每条路径携带：atom_map_pairs / bond_edits / stereo_contract

compute_policy:
  core_cycloaddition: MULTIFIDELITY       # L4 起步，残差递归
  dipole_generation: DESCRIPTOR_ONLY
  peripheral_loss: DESCRIPTOR_ONLY
  explicit_coordination: DISABLED
  explicit_solvent_mechanism: DISABLED
  solver_floor: K0_EFFECTIVE              # 有效终态模型，不声称严格 K0

physical_model:
  level: 0                                # 0 | 1 | 2a | 2b | 3（数据集级，非反应级）
  intrinsic_operator: DESCRIPTOR_TO_P     # R0: DESCRIPTOR_TO_P；R1+: TST
  competition_operator: NORMALIZED_FLUX
  environment_closure: DISABLED           # Level 1 起 ENABLED
  env_gauge: SUM_TO_ZERO                  # Σ_j δG_j = 0
  env_input_forbidden: [temperature, concentration, time]
  env_freeze_intrinsic: true              # Level 1 中 ΔG‡_int 冻结
  loss_operator: SOFTPLUS_POSITIVE_LINK   # R0 为正值链接；R1+ 含 log Σk 可称物理
  loss_inputs_include_log_sum_k: false    # R1+ 置 true
  loss_resolution: EFFECTIVE_TOTAL        # Level 2b 起 SPLIT_GEN_PERIPHERAL
  loss_product_specific: false            # Level 2a 起 true
  gen_loss_gated_by_generation_mode: true # DIRECT 时 L_gen 结构性置零

condition_run_refs: [RXN31, RXN32]        # 同一 ReactionSystem 共享本征图

status: GRAPH_READY
```

**五类信息**：反应属于什么类型、核心反应物是什么、有哪些竞争路径、需要计算什么、后续如何建模。

### 9.3 产物对象

| 对象 | 给 | 内容 |
|---|---|---|
| `ReactionSystem` | Blackboard | species + classification |
| `CycloadditionGraph` | RPH-C（经 Orchestrator） | pathways + 成断键 + 立体化学 + ts_refs |
| `ComputeIntent` | RPH-C | 每个 pathway.ts_ref 的 L 等级义务、构象采样策略 |
| `PhysicalModelSpec` | RPH-F/M | 算子选择、Level、特征槽位、closure allowed_models |

---

## 10. 17 体系的开发任务重组

### 10.1 简化对照（用户提供）

| 体系 | 原计划 | V5.2 |
|---|---|---|
| SYS02 · Rxn 2 | 完整氧化及多枢纽网络 | 保留不同候选硝酮身份，仅算相关环加成 |
| SYS04 · Rxn 4–9 | 脱保护、环氧开环及捕获副反应 | 生成硝酮结构，算核心环加成 |
| SYS05 · Rxn 10–23 | 二聚、热分解及自由基网络 | 核心环加成 + 基础稳定性描述符 |
| SYS06 · Rxn 24–28 | MgBr₂ 显式配位与多机理图 | 单一本征图 + 环境调质学习 |
| SYS09 · Rxn 31 | 区域竞争及热降解网络 | 完整区域及立体竞争 |
| SYS14 · Rxn 36–45 | 硝基还原、过还原及缩合网络 | 缩合/组装型硝酮生成 + 核心环加成 |
| SYS15 · Rxn 46 | 仲胺氧化及二烯副反应 | 氧化型硝酮生成 + 多环加成位点 |

SYS02 中不同活性硝酮的结构身份**必须保留**（它们是不同化学物种），但不完整计算生成机理。

**与仓库审计数据的对应 [现状]**：`.v5_local/audit/audit_report.v1.json` 记录 50 行、47 编号实验 + 1 无编号、17 组底物字符串、19 组结构对。方案中的“17 体系、48 实验”与此基本一致（48 = 47 + 1 无编号行）。SYS 编号与 Excel 实验编号的映射**不在仓库中**，需在 Wave 0 建立 `SYSxx ↔ experiment_id` 对照表。

### 10.2 四个开发工作包

| WP | 开发内容 | 优先级 | 对应 §6.1 |
|---|---|---|---|
| A | 数据规范化及三分类（P1） | P0 | P1 |
| B | 活性偶极体结构生成（P2，含 OXIDATION/CONDENSATION SMARTS 模板） | P0 | P2 |
| C | RR/DR 核心竞争图与计算工单（P3 + ComputeIntent） | P0 | P3/P4 |
| D | 极简物理方程及 F/M 接口（PhysicalModelSpec） | P0 | P4 |

删除原计划中独立的复杂副反应网络开发任务，转化为未来的残差诊断能力（§7）。

### 10.3 五阶段实施目标

| Phase | 目标 | 规模 | 验收 |
|---|---|---|---|
| 1 | 现有真实数据全部形式化 | 17 体系、48 实验 | 三分类完成；SYSxx↔experiment_id 对照表；有效体系计算图 |
| 2 | 核心环加成批量计算 | 同上 | 构象、RR/DR 路径、TS/IRC、能量数据（L3/L2） |
| 3 | 基础物理机器学习 | 同上 | Ridge/GAM/NAM/MLP 在 Level 0/1 的 OOF 比较 |
| 4 | 扩大数据规模 | → ~10,000 | 分类体系与调度架构不改 |
| 5 | 残差驱动递归研究 | 按需 | 自动归纳信息缺口，按需补充计算 |

**17 体系用于流程开发与契约验证，不在此阶段拟合大量独立物理参数。** 真正的非线性函数学习与递归规律发现需后续更充分数据。

---

## 11. 开发任务分解与验收

### 11.1 Wave 0：契约冻结（P 侧）

| 任务 | 内容 | 验收 |
|---|---|---|
| P-W0-1 | `rph-p/5.2` schema 与 `endpoint_basis` 扩展 | 契约测试通过；旧 `reaction_graph.v1` 可只读适配 |
| P-W0-2 | `search_scope_hash` 定义（Site/Regio/Stereo 枚举规则版本） | 同输入哈希稳定；规则变更哈希变化 |
| P-W0-3 | SYSxx ↔ experiment_id 对照表 | 17 体系全部映射；SYS08 阻断状态保留 |
| P-W0-4 | PREDICTIVE 模式下 `_match_candidate_product` 的旁路逻辑 | **不**与来源行产物比对；单测覆盖泄漏场景 |
| P-W0-5 | D-1 裁决（CPCM vs 气相）对 `compute_policy.solvent_model` 的影响 | 见架构规范 §12.1 |

### 11.2 Wave 1：四工作包

| WP | 任务 ID | 内容 | 验收标准 |
|---|---|---|---|
| A | P-A-1 | `generation_mode` 确定性规则（从试剂/前体模式） | 17 体系分类与用户表一致；歧义进 REVIEW_REQUIRED |
| A | P-A-2 | `dipole_family` / `molecularity` 识别 | 单测覆盖分子内/间 |
| B | P-B-1 | OXIDATION SMARTS 模板库（`config/mechanism_templates.yaml` 新增 `dipole_generation` 段） | 模板只做结构转换，不进入动力学类别 |
| B | P-B-2 | CONDENSATION SMARTS 模板库（含环氧开环） | 同上 |
| B | P-B-3 | `resolve_dipole` 钩子 + 决策缓存 | REPLAY 模式无 LLM |
| C | P-C-1 | Site 枚举（所有合理不饱和键） | 对 17 体系枚举结果可人工复核 |
| C | P-C-2 | Regio × Approach 枚举 + 产物身份去重（§2.3），Stereo 由产物推导 | 同一产物多属性组合合并 |
| C | P-C-3 | 候选产物生成 + 原子映射 + 成断键（复用 `checks.compile_step`） | G1 通过率；`[3+2]` 两新 σ 键规则 |
| C | P-C-4 | 镜像 TS 枚举规则（默认合并为同 Pathway，P-D-5）与 `reaction_order` 标注 | 对映体处理一致；分子间路径级数正确 |
| C | P-C-5 | `ComputeIntent` 生成（L 等级、构象策略） | 与 `plan_jobs` 兼容 |
| D | P-D-1-1 | `PhysicalModelSpec` 生成（Level 0/1/2a/2b） | 算子/槽位/closure/规范/门控与 §9.2 一致 |
| D | P-D-1-2 | G2 校验：反应级数一致性、动力学区制声明、环境/损耗无重复计数、\(\sum_j\delta G_j=0\) 规范 | 单测覆盖分子间/分子内混合、DIRECT 门控、并行/序贯标注 |

### 11.3 Wave 2：递归接口

| 任务 ID | 内容 | 验收 |
|---|---|---|
| P-R-1 | `REVISION_REQUESTED` 状态处理：新增路径 → `revision+1` | 旧 revision 只读保留 |
| P-R-2 | L 等级升级请求的 `ComputeIntent` 增量生成 | 只新增/失效义务 |
| P-R-3 | 描述符化外围过程 → 显式图节点的激活路径（ADR-017 扩展） | 激活记录带触发工单 ID |

---

## 12. 待决事项

| 编号 | 问题 | 选项 | 建议 |
|---|---|---|---|
| P-D-1 | `generation_mode` 归属层级 | (a) ReactionSystem 级；(b) ConditionRun 级 | **(b)**；ReactionSystem 只记录活性偶极体身份（ADR-026） |
| P-D-2 | R0 级无 TS 时 \(p_j\) 如何得到 | (a) 直接学习 \(p_j\)；(b) FMO 能隙代理 TST | **(a)**，标注 `DESCRIPTOR_TO_P`；FMO 代理仅作特征 |
| P-D-3 | SYS 编号来源 | 用户提供 vs 仓库重建 | Wave 0 建立 `SYSxx ↔ experiment_id` 对照表并提交 |
| P-D-4 | 分子间 \([\text{limiting reagent}]\) 取值 | (a) 初始浓度；(b) 平均浓度 | 第一代 (a)，标注有效近似；Level 3 启用 K3 |
| P-D-5 | 对映 TS 的枚举与 er 定义 | (a) 镜像 TS 合并为同 Pathway；(b) 手性介质下分 Pathway | (a) 默认；(b) 需 `chiral_face` 属性，第二阶段 |
| P-D-6 | \(w_\alpha\) 的构象库完备性判据 | 能量窗口 / 相对布居阈值 | 由 RPH-C L4 `energy_window_kcal` 决定，P 只消费 |
| P-D-7 | \(\kappa\) 是否允许路径特异 | (a) 全路径相等（默认）；(b) 外部给定 | (a)；(b) 需外部证据且与 \(\Delta G^\ddagger\) 不可辨识 |
| P-D-8 | 动力学区制自动判定 | 当前无确定性判据 | 第一代人工声明 + G2 校验；第二阶段由 C 的构象互变能垒推断 |

---

## 13. 冻结设计决策（RPH-P 专属 ADR）

| 编号 | 决策 | 状态 |
|---|---|---|
| ADR-P-01 | 四分类维度 A–D，`generation_mode` 三值，归属 ConditionRun | 冻结 |
| ADR-P-02 | 核心图完备性 = 声明搜索范围内产物身份完整枚举 | 冻结 |
| ADR-P-03 | Stage 1/3 默认描述符化，不建基元边 | 冻结 |
| ADR-P-04 | 同一 ReactionSystem 的 ConditionRun 共享本征图 | 冻结 |
| ADR-P-05 | Pathway 分层定义：ReactantState × Approach → TS → Product；唯一性由产物身份决定 | 冻结 |
| ADR-P-06 | 一个 Pathway 对应多个显式 TS 构象；**\(g_j\equiv1\)**，不另设简并度 | 冻结 |
| ADR-P-07 | 硝酮 E/Z 归 \(w_\alpha\)（反应物构象），不是路径属性 | 冻结 |
| ADR-P-08 | Stereo 由产物结构推导，不是枚举输入 | 冻结 |
| ADR-P-09 | 五状态 + ASSEMBLED join + 三异常状态；COMPILED 可重入 | 冻结 |
| ADR-P-10 | QC 等级升级（反应级）与模型 Level 升级（数据集级）分离 | 冻结 |
| ADR-P-11 | 三道 Gate G0–G2；G2 校验动力学区制与反应级数 | 冻结 |
| ADR-P-12 | Level 0–2 为有效终态模型，不声称严格 K0 | 冻结 |
| ADR-P-13 | \(\kappa\) 全路径相等；\(k_BT/h\) 仅绝对速率需要 | 冻结 |
| ADR-P-14 | \(f_{\theta,\mathrm{env}}\) 单一共享 + 低秩；\(\sum_j\delta G_j=0\) 规范；禁 \(T\)/浓度/时间输入；Level 1 冻结 \(\Delta G^{\ddagger,\mathrm{int}}\) | 冻结 |
| ADR-P-15 | \(\mathcal L_{\mathrm{eff}}\) 输入含 \(\log\sum_l k_l^{\mathrm{eff}}\)（R1+）；Level 0 不依赖 \(j\) | 冻结 |
| ADR-P-16 | \(\mathcal L_{\mathrm{gen}}\) 对 DIRECT **结构性门控置零**；\(\mathcal L_{\mathrm{gen}}+\mathcal L_{\mathrm{periph}}\) 仅在不同物种序贯时可加 | 冻结 |
| ADR-P-17 | `generation_mode` 仅作门控与 \(f_{\theta,\mathrm{gen}}\) 截距，禁入 \(f_{\mathrm{env}}\)/\(f_{\mathrm{loss}}\) | 冻结 |
| ADR-P-18 | PREDICTIVE 模式枚举来源行未出现产物，`endpoint_basis: enumerated_candidate` | 冻结 |
| ADR-P-19 | 递归决策用 VoI/(Cost+ε)，候选动作由确定性规则生成 | 冻结 |
| ADR-P-20 | 三个 DSH 能力：`resolve_dipole` / `resolve_pathway` / `diagnose_residual` | 冻结 |
| ADR-P-21 | REVIEW_REQUIRED 四个出口：确认 / 纠正 / 阻塞 / 延迟通过（带 `assumed_stereo`） | 冻结 |

---

## 14. 科学立意：残差即尚未被理解的化学

| 科学活动 | 传统计算有机化学 | RPH V5.2 范式 |
|---|---|---|
| 模型建立 | 尽可能完整地提出机理 | 建立最小充分物理模型 |
| 量化计算 | 尽可能计算所有候选路径 | 优先计算核心化学过程 |
| 复杂环境 | 逐个构建详细机理 | 通过物理闭合函数归纳 |
| 异常现象 | 单独研究每个案例 | 从大规模残差中识别共性 |
| 新机制发现 | 依赖化学家经验 | Agent 驱动定向研究 |
| 理论演化 | 局部经验规律积累 | 可递归升级的统一模型 |

\[
\begin{aligned}
\widehat Y_n&=\mathcal O_n\circ f_{\theta_n}(X_n)\\
r_n&=Y_{\mathrm{exp}}-\widehat Y_n\\
\Delta X_n&=\mathrm{Discovery}(r_n,X_n)\\
X_{n+1}&=X_n\cup\Delta X_n
\end{aligned}
\]

每轮递归检验：**已有物理知识是否足以解释宏观化学现象？若不足，最少还需引入什么？**

研究目标从产率预测提升至**最小充分物理描述**（Minimal Sufficient Physical Representation）。

\[
\boxed{\mathrm{Physics}\rightarrow\mathrm{ML}\rightarrow\mathrm{Residual}\rightarrow\mathrm{Recursion}}
\]

---

## 附：核实范围

| 已核实 [现状] | 方式 |
|---|---|
| `compile.py` 要求 pathway 产物为来源行显式产物 | 阅读 `_compile_pathway` L637–656 |
| `compile.py` 支持 `origin.precursor_species_ids` 分层 | 阅读 L448–463 |
| `[3+2]` 模板强制 `bond_edits_per_step=2` | 阅读 `templates.py::LOCAL_RULES` |
| `mechanism_templates.yaml` 无硝酮生成模板 | 阅读全文 |
| 审计：50 行 / 47+1 实验 / 17 底物字符串 / 19 结构对 / 41 点产率 / 4 dr | 阅读 `.v5_local/audit/audit_report.v1.json` |
| `PATHWAY_KINDS` 含 `stereo_branch`/`regio_branch` | 阅读 `contracts.py` L148 |

| 未核实 | 说明 |
|---|---|
| V5.1 上一版设计文档 | 不在仓库 |
| SYS01–17 审计与分类依据 | 不在仓库；用户提供 |
| SYSxx ↔ experiment_id 映射 | 需 Wave 0 建立 |

本文档为开发方案，**未修改仓库代码**。
