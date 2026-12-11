# RPH-C V5.1 开发方案
## 整体提速与计算流程重构：CREST/GFN-FF + GFN2-xTB + Reverse SE-GSM + Multi-fidelity DFT

> **2026-12-11 修订注记**：本档 §2.6 的「生产默认引擎改为 CREST/GFN-FF」已被实测推翻——
> CREST iMTD-GC 在 138–139 原子硅保护底物上 23.4 h 未完成（中间系综 4.4–5.1 万帧，
> `crest_search_incomplete`），L4 生产默认因此改为 **ETKDGv3 + GFN-FF**
> （profile `v5_L4_etkdg_gfnff_gfn2_r2scan3c_v1`）；CREST 保留为 `engine: crest`
> 可选引擎。其余计算协议（GFN2 tight 全窗精修、电子能排序、r²SCAN-3c 单点、取消
> HF-3c/mRRHO）不变。当前口径以
> [`V5_L4_ELECTRONIC_ENERGY_CALIBER.md`](V5_L4_ELECTRONIC_ENERGY_CALIBER.md) 为准；
> 本档保留为 2026-12-08 的历史决策记录，不再逐条改写。

- **文档性质**：RPH-C 模块开发方案与计算协议冻结；不是实现报告，也不是 Benchmark 报告
- **版本**：v1.0（2026-12-08）
- **适用模块**：RPH-C（`rph_core/v5/planning/`、`bin/rph-c`），以及它向 RPH-F 交付的资产与描述符
- **上位文档**：[`RPH_V5_Agentic_Architecture_Spec.md`](RPH_V5_Agentic_Architecture_Spec.md)（E/P/C/F/M 边界、六条铁律、三级 IR、Orchestrator）、[`RPH_POST_STAGE1_RESEARCH_ROADMAP.md`](RPH_POST_STAGE1_RESEARCH_ROADMAP.md)（WP0–WP10、H1–H6、M0–M6）
- **相关文档**：[`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md)（交换格式与 CLI 契约）、[`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md)（L4 双任务版）、[`V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`](V5_L4_AVGFLOW_WORKFLOW_DESIGN.md)、[`RPH_P_V5.2_DEVELOPMENT_PLAN.md`](RPH_P_V5.2_DEVELOPMENT_PLAN.md)（P 侧反应分类与核心竞争图）、[`RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](RPH_V5_STAGE1_DEVELOPMENT_PLAN.md)
- **核验基线**：`origin/main` @ `e9a77ea`（V5-C 集成状态）；GSM 实验入口在 `feat/v5-reverse-gsm-pilot` @ `aa18aa4`
- **冻结日期**：2026-12-08（Wave 0 契约冻结前，本方案即为讨论基线）

标注约定（与 [`RPH_P_V5.2_DEVELOPMENT_PLAN.md`](RPH_P_V5.2_DEVELOPMENT_PLAN.md) 一致）：

| 标注 | 含义 |
|---|---|
| **[现状]** | 已对照本仓库代码/配置核实，附证据位置 |
| **[拟议]** | 本方案提出的设计决策，尚未实现 |
| **[裁决]** | 本方案对既有文档或既有实现的修改，需要队友知晓 |
| **[待决]** | 需在 Wave 0 由两位开发者共同裁决 |
| **[预算]** | 未经实测的成本/加速估计，不是承诺值 |

---

## 0. 摘要、范围与验收边界

### 0.1 一句话目标

RPH-C V5.1 的目标不是增加更多高级别量化功能，而是**用更少的计算资源获得更多可解释、可比较、可复用的本征物理信息**，使 [3+2] 环加成数据生产进入万条级规模。

### 0.2 本轮冻结的三个核心计算算子

```text
+---------------------------+   构象空间搜索   CREST/GFN-FF
|  1. Conformer Ensemble    |   低成本、足够覆盖的分子系综
+---------------------------+
+---------------------------+   反应空间搜索   Reverse SE-GSM / GFN2-xTB
|  2. Reaction Path         |   从产物优势构象反向生长路径，获得 TS 与 INT 候选
+---------------------------+
+---------------------------+   驻点验证与电子结构 Multi-fidelity QC
|  3. Multi-fidelity Assets |   有限的高级别计算，充分的物理描述符
+---------------------------+
```

RPH 的研究逻辑不变：

```text
RPH-P : 化学反应空间的定义
RPH-C : 本征物理信息的计算      <- 本方案的范围
RPH-F : 物理化学信息的结构化
RPH-M/T: 宏观规律与残差学习
```

### 0.3 本轮在 / 不在范围内

| 在范围内（P0） | 不在范围内（P2 或不做） |
|---|---|
| CREST/GFN-FF 正式接入生产流程 | AvgFlow 重训、自研 CUDA 构象生成 |
| 候选去重 + GFN2 自适应精修预算 | 全系综逐构象 DFT 热化学 |
| Reverse SE-GSM/GFN2 接入 Planner/Executor | PES2TS 替换 GSM |
| 有限弦优化 + Climbing Image | 高成本响应性质（NMR 等） |
| 化学正确的 TS 与端点验证 | 开壳层/自由基 GSM（上游 pyGSM 限制，见 §3.8） |
| L3→L2 几何继承、Hessian/频率复用 | 分布式调度系统重写 |
| F1–F4 基础描述符、核时统计 | 新的构象生成模型训练 |

### 0.4 验收口径：三个"不要"

1. **不要把"降低理论级别"等同于"算法加速"。** 选择性执行 L2 后，必须同时报告覆盖率与科学信息损失（§9.4、§10.2）。
2. **不要用"快速放弃困难分子"制造虚假加速。** 综合指标是 `C_valid_TS = 全部成功及失败计算消耗的 CPU 核时 / 正确验证的 TS 数量`（§9.4）。
3. **不要让模拟数据通过真实量化质量验收。** dry-run 资产必须与真实资产在契约层可区分（§8.5）。

### 0.5 与既有文档的裁决关系 [裁决]

V5.1 **不推翻** 架构规范的六条铁律与三级 IR，只修改下列计算协议决策：

| 既有文档 / 决策 | 原文要点 | V5.1 修订 | 理由 |
|---|---|---|---|
| [`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md) v1.1 | L4 = AvgFlow 64M GPU 生成 + CPU 精修两任务；运行期零 CREST | **保留 AvgFlow 两条 job 作为可选引擎**；V5.1 生产默认改回 **CREST/GFN-FF**；AvgFlow 重训与手性修复降为 P2 | CREST/GFN-FF 已在本地 Benchmark 进入可接受耗时；AvgFlow 不阻塞生产 |
| [`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md) D4/D9 | 逐构象 HF-3c + mRRHO 热化学（top100） | **取消强制**；电子能系综为主，热化学只在代表性体系校准 | RTCONF55-16K 显示经济化协议可 10–30×，相对自由能误差约 0.4–0.7 kcal/mol |
| [`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md) §3.2 | `qc_asset.v1` 覆盖 SP/OPT/TS/FREQ/IRC/PEB | **新增路径资产类型**（`ReactionPathAsset`，§8.4）；`peb_scan` 保留为回退引擎 | GSM 路径节点/梯度/候选无法塞进单个驻点资产 |
| [`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md) §3.3 | 三张特征表 F1–F4 基础字段 | **扩展** F1–F4 字段（不改变表结构） | 新描述符可在既有 parquet 长表中以 `feature_id` 扩展 |
| [`RPH_P_V5.2_DEVELOPMENT_PLAN.md`](RPH_P_V5.2_DEVELOPMENT_PLAN.md) §1.1 | Stage 1/2/3 划分与"核心环加成完整量化" | **不变**；V5.1 只改 Stage 2 的计算算子与预算 | 模块边界不变，RPH-P 仍是唯一反应图权威 |
| 本轮 GSM 架构 | 正向 GSM（R→P 两端点） | **逆向、产物驱动**（P→TS→R/INT） | 产物立体化学已由 RPH-P 确定，且无需预构造严格匹配端点 |

**模块边界不变**：RPH-C 可以发现与现有反应图不一致的新路径，但**不得静默修改 RPH-P 已审批的反应图**（§3.6）。

---

## 1. 总体架构与新旧方案对照

### 1.1 RPH-C V5.1 计算流水线

```text
RPH-P 已审批 reaction_graph.v1 (含 forming_bonds, 立体化学)
        |
        v
[L4] CREST/GFN-FF 采样 -> 候选去重 -> GFN2-xTB OPT (自适应预算) -> 电子能系综
        |                                                        |
        |  反应物系综 = 本征参考能 E(R_ref) + F2 描述符            |
        v                                                        v
[L3] 产物构象 -> Reverse SE-GSM/GFN2 (Growth -> String Relax -> Climbing Image)
        |                 -> TS 初猜 + INT 候选 + 路径节点
        v
     GFN2 OptTS (分级预算) + Freq -> r2SCAN-3c SP/EnGrad
        |                 -> TS 化学验证 (虚频方向投影)
        v
[L2] 选择性: 继承 L3 TS 几何 + Hessian -> B97-3c OptTS/Freq/IRC -> DFT SP 桥接
        |
        v
[L1] 锚点: 核心体系的 ωB97X-D4 / revDSD-PBEP86-D4 高精度能量
        |
        v
qc_asset.v1.* + ReactionPathAsset -> RPH-F (F1–F4) -> RPH-M/T
```

全量计算 L4/L3；L2/L1 按研究需求与质量门选择性升级。PEB 保留为 GSM 失败时的备用引擎。

### 1.2 新旧方案对照

| 模块 | 原有方案 | V5.1 推荐方案 |
|---|---|---|
| 构象搜索 | CREST/GFN2 | **CREST/GFN-FF** |
| 构象精修 | 大量构象逐一精修 | 去重后有限 GFN2 OPT |
| 构象电子结构 | HF-3c 独立 SP | **GFN2 原生性质优先** |
| 系综自由能 | 大量 mRRHO 计算计划 | 电子能系综为主，热化学按需 |
| 反应路径搜索 | PEB 限制性扫描 | **Reverse SE-GSM/GFN2** |
| TS 初猜 | 扫描峰值 | 有限弦优化 + Climbing Image |
| TS 优化 | 完整 OptTS | 优质初猜 + 分级预算 |
| Hessian | 各阶段独立生成初猜 | 跨阶段复用已有 Hessian |
| L2 路径搜索 | 再次 PEB | 直接继承 L3 TS |
| 高级别 DFT | 批量执行 | 选择性精修 |
| 描述符 | 主要使用最终驻点 | 同时利用系综、路径及电子结构 |
| 计算调度 | 单任务占用 20 核 | 按任务类型分配 CPU |

### 1.3 本轮开发目标（建议验收目标，非实测）

| 指标 | 目标 |
|---|---|
| 相对旧 CREST/GFN2 流程 | **5–10×** 整体降本 |
| 相对当前 GFN-FF 流程 | **1.5–2×** 进一步加速 |
| 普通 68 原子单边 L4+L3 | **≤ 2 h** 首轮工程预算 |
| 已接受科学资产 | **100%** 通过对应化学质量门 |

**以上均为建议验收目标，而非已实测的全流程加速比。** [预算] 尤其注意：选择性执行 L2 后，必须同时比较计算覆盖率与科学信息损失（§9.4），不能把降低理论级别直接等同于算法加速。

### 1.4 降本来源分解 [拟议]

| 来源 | 手段 | 预期贡献（假设） |
|---|---|---|
| 构象搜索 | GFN-FF 代替 GFN2 采样 | 采样阶段 10–30×（50–100 原子体系，文献值） |
| 构象精修 | 去重 + 自适应预算，取消全系综 HF-3c/mRRHO | 精修阶段 45 min → 15–30 min（68 原子，[预算]） |
| 反应路径 | 产物驱动逆向搜索 + 有限弦优化 | 路径生成 30 min → 10–25 min（[预算]） |
| 跨级别复用 | L3→L2 TS/Hessian 继承、频率去重 | 消除重复 OptTS/Freq |
| 调度 | 按任务类型分配核数 | 提高每日正确反应边吞吐 |

---

## 2. L4：构象搜索与电子结构计算优化

### 2.1 冻结构象搜索主流程 [裁决]

现阶段不再继续比较大量构象生成软件，也不再以 AvgFlow 手性修复作为阻塞任务。V5.1 生产默认路线冻结为：

```text
CREST/GFN-FF  ->  Candidate Selection  ->  GFN2-xTB OPT  ->  Ensemble
```

| 环节 | 责任 | 输出 |
|---|---|---|
| CREST/GFN-FF | 低成本构象空间采样 | 原始候选帧（全部保留） |
| Candidate Selection | 能量窗口 + 结构多样性 + 反应中心几何 | 待精修候选集 |
| GFN2-xTB OPT | 有限预算的精修与去重 | 精修构象 |
| Ensemble | 按 GFN2 电子能排序 | 电子能系综（排序依据唯一） |

### 2.2 推荐初始参数（第一轮 Benchmark 配置，非永久固定值）

| 参数 | 建议配置 |
|---|---|
| 构象生成引擎 | CREST |
| 初始势能面 | GFN-FF |
| 初始能量窗口 | 10–15 kcal/mol |
| 候选筛选 | 能量、结构多样性、反应中心几何 |
| GFN2 精修预算 | 128–256 个起步 |
| 困难分子精修预算 | 自适应扩展至 512 或更多 |
| 最终能量窗口 | 6–10 kcal/mol |
| RMSD 去重阈值 | 0.5 Å 起步 |
| 最终排序依据 | GFN2 电子能 |
| 热化学修正 | 非强制 |

### 2.3 必须保留完整原始采样资产 [裁决]

不应因为生产流程只精修 256 个构象，就直接删除其余 GFN-FF 候选。

- 原始候选帧、能量、筛选日志必须落盘并计入资产清单（§8.4）。
- 未来如需补算，直接复用原始候选，**无需重新运行 CREST**。
- 原始资产与精修资产分目录、分 manifest，避免"重算精修"误删采样。

### 2.4 自适应构象精修，而非固定数量暴力计算 [拟议]

GFN-FF 已生成大量候选，进一步提速的重点从采样转移到 GFN2 精修阶段。

| 批次 | 累计精修数量 | 主要目的 |
|---|---|---|
| Batch 1 | 64 | 建立初始低能系综 |
| Batch 2 | 128 | 检查新低能盆地 |
| Batch 3 | 256 | 完善构象覆盖 |
| Batch 4 | 512 | 困难体系补算 |
| Batch 5 | 1024 | 特殊困难体系 |

每批完成后检查：最低能量、独立低能盆地数量、关键构象描述符稳定性。

初始终止条件：

- 连续两个批次最低能量变化小于 **0.3 kcal/mol**；
- 关键系综描述符变化小于预设阈值；
- 反应相关构象盆地不再明显增加；
- 已达到最低采样预算及化学质量要求。

**仅凭局部收敛不能证明全局采样充分。** 对存在独立参考系综、复杂大环或反应构象覆盖不足的体系，应适当增加预算。自适应终止（P1）不阻塞 P0：第一代可以先跑固定 256 候选 + 记录收敛诊断。

### 2.5 取消非必要的全系综高级别计算 [裁决]

此前讨论的 top100 HF-3c SP + mRRHO 方案，不再作为正式生产流程的强制任务。

| 计算项目 | V5.1 执行策略 |
|---|---|
| GFN-FF 构象采样 | 保留 |
| GFN2 几何优化 | 保留 |
| GFN2 电子能 | 保留 |
| GFN2 电荷及 WBO | 保留 |
| 每个构象 HF-3c SP | 取消强制 |
| 每个构象 Hessian | 取消强制 |
| 每个构象 mRRHO | 取消强制 |
| 完整构象自由能 | 代表性体系校准 |

依据：2024 年 RTCONF55-16K Benchmark 证明，经济化构象分析协议可使完整 CENSO 流程加速 10–30 倍，测试集上相对自由能误差约 0.4–0.7 kcal/mol。但 RPH 更激进的**纯电子能系综**仍必须通过消融实验（Benchmark C05）确认信息损失。

### 2.6 与 AvgFlow 双任务路线的关系 [裁决]

仓库当前 `origin/main` 已实现 L4 双任务：`conformer_generate`（AvgFlow 64M，GPU）→ `conformer_search`（CPU，GFN2 opt + 立体过滤 + 去重 + 窗口 + 热化学），profile 为 `v5_L4_avgflow64m_gfn2_hf3c_v1` [现状]（见 `config/defaults.yaml` 的 `v5.levels.L4`）。

V5.1 的处理：

1. **生产默认引擎改为 CREST/GFN-FF**；L4 的 `conformer_generate` obligation 在默认 profile 下不生成（或标记 `engine: crest_gfnff`）。
2. AvgFlow 两条 job、立体过滤、去重与资源分类（GPU/CPU）**保留在代码中**，作为可选后端；切换后必须满足相同的 L4 契约（同一 `conformer_search` 资产语义、F2 只读该资产）。
3. 无论使用哪个采样引擎，**GFN2 精修、去重、能量窗口与系综排序是共享阶段**，因此 V5.1 的 `conformer_policy` 改动与引擎选择解耦。
4. AvgFlow 重训、手性修复、GPU 立体门控调参属于 P2 研究任务，**不阻塞**本轮生产。

> [待决] 是否保留 `conformer_generate` 作为 L4 的默认第一段？本方案建议：默认关闭，profile 里以显式 `engine: crest` 覆盖，保留配置开关以便 A/B。

### 2.7 文献依据

Grimme 团队 2021 年研究：GFN-FF 使典型 50–100 原子体系的 CREST 计算加速 10–30 倍；CRENSO 工作进一步证明低成本构象生成 + 较高级别精修相结合的合理性。这与 RPH 当前 Benchmark 方向一致。详见 §13 文献 1、3、4。

---

## 3. L3：用逆向 SE-GSM 替代固定 PEB

这是本轮 RPH-C **最重要的算法层修改**。

### 3.1 产物驱动的逆向搜索 [裁决]

按最新讨论，RPH-C 不需要提前构建一对严格匹配的反应物和产物端点：

```text
P_low-energy --Reverse SE-GSM--> TS -> R / INT
```

这样既可利用产物中已经确定的立体化学信息，也可从产物对应的能量盆地反向探索其反应路径。

对 [3+2] 环加成，RPH-P 已知道两根新形成的化学键。只需把正向成键信息转换为逆向 GSM 的驱动坐标：

```text
Forward reaction:   FORM A D     FORM C E
Reverse GSM:        BREAK A D    BREAK C E
```

**索引纪律 [裁决]：** 真实运行时必须完成 `AtomUID/AtomMap -> XYZ 原子索引` 的转换，不能直接混用不同的索引体系。转换必须在 planner 阶段完成并记录到路径资产（`atom_uids`，§8.4），GSM 后端只接受 1-based XYZ 索引。

**科学限制：** 逆向 GSM 找到的是**指定产物盆地**对应的反应通道，其路径可用于分析优势反应途径，但不能仅根据产物最低能构象就断定其对应正向最低能垒。因此仍需要少量产物构象竞争（§3.4）以及独立反应物参考能（§5.2）。

### 3.2 SE-GSM-Lite 的三阶段 [拟议]

推荐正式研究以下三个阶段，而不是一上来跑完整 GSM：

| 阶段 | 主要操作 | 目的 |
|---|---|---|
| Growth | 沿逆向成断键方向生长节点 | 快速建立路径 |
| String Relaxation | 有限轮次弦优化 | 修正反应方向与路径连续性 |
| Climbing Image | 集中优化最高能节点 | 获得高质量 TS 初猜 |

随后统一交给 ORCA GFN2 OptTS 做最终精修。

SE-GSM 的理论优势在于路径切向量可以动态变化：

$$
\mathbf g_\perp = (\mathbf I - \mathbf t\mathbf t^{\mathrm T})\,\nabla E
$$

通过降低路径法向梯度，使路径更接近真实的最小能量路径，而不必始终沿人为指定的一维反应坐标运动。

**但要如实记录成本。** 完整 GSM 不一定比限制性扫描快：2024 年 *PCCP* 直接对照中，GSM 与限制性扫描平均分别使用 745 与 627 次梯度计算，但 GSM 路径更连续、可减少重新扫描。**因此 GSM 的收益应按"最终正确 TS 的成功率与总计算成本"衡量，而不是单纯比较路径生成耗时。**

### 3.3 冻结第一代 GSM 配置 [裁决]

```yaml
path_search:
  primary: reverse_se_gsm
  fallback: peb
  direction: product_to_reactants

  gsm:
    backend: pygsm
    method: GFN2-xTB
    coordinate_type: DLC

    num_nodes: 12
    max_gsm_iters: 20
    max_opt_steps: 8
    only_climb: true

    timeout_seconds: 1800

    initial_product_conformers: 1
    max_product_conformers: 3
```

说明：

- `max_gsm_iters` 在当前 pyGSM 实现中同时涉及生长及后续优化阶段，**并非严格的总梯度调用次数上限**。必须记录真实梯度调用次数（§8.4 `gradient_calls`），必要时增加独立的总预算控制（例如 `max_gradient_calls`）。[待决]
- `timeout_seconds: 1800` 是单条路径的墙钟上限；超时视为路径失败并保留证据，不得静默重试无限次。
- `only_climb: true` 表示只对最高能节点做 CI 精修；完整 GSM（P04）仅用于 Benchmark 对照。

### 3.4 逐级路径搜索策略 [拟议]

每条已审批 RR/DR 反应边独立执行搜索：

1. 先用**最低能产物构象**执行一次逆向 SE-GSM。
2. 若已获得正确 TS（§4.4 验证通过），停止。
3. 若存在不同低能产物盆地、竞争路径能量接近（ΔΔE‡ 小于阈值）或初猜失败，再增加其他产物构象（最多 `max_product_conformers`）。
4. 不建议一开始就对所有低能产物构象执行完整 GSM。

### 3.5 中间体自动识别 [拟议]

GSM 路径中的局部能量极小点**只能视为潜在中间体**：

| GSM 路径现象 | 后续操作 |
|---|---|
| 单峰且连接正确 R/P | 协同反应候选 |
| 多峰，中间存在局部极小 | 提取 INT 候选 |
| INT 优化收敛且无虚频 | 确认局部极小值 |
| INT 两侧存在正确 TS | 分步机理证据 |
| 优化后中间体消失 | 不建立正式 INT |
| 拓扑或反应中心不匹配 | 保留异常证据，提交 RPH-P 审计 |

### 3.6 与 reaction_graph 的边界 [裁决]

RPH-C 可以发现与现有反应图不一致的新路径，但**不能静默修改 RPH-P 已审批的反应图**：

- 新路径、新 INT、异常拓扑写入 `path_audit.v1`（建议新增），状态为 `revision_requested`；
- RPH-P 复核后才允许生成新的图版本；
- 主流程继续使用已审批图，不因异常路径阻塞。

### 3.7 与现有 product-first PEB 的关系 [裁决]

`origin/main` @ `e9a77ea` 已实现"产物优先 PEB 扫描 + TS 鞍点门控"（`rph_core/v5/planning/scan_direction.py`）[现状]。V5.1 的 SE-GSM 是其**替代方案**，但 PEB 不删除：

- Benchmark P00/P01 必须保留：P00 = 当前 V5 PEB 实际协议，P01 = 旧版逆向 PEB；
- 生产协议为 `primary: reverse_se_gsm, fallback: peb`；
- 只有 Wave 3 Benchmark 通过后，才把 GSM 设为默认生产协议。

### 3.8 已知限制：开壳层与多重度 [现状]

已提交的 GSM 实验入口（`scripts/v5/reverse_gsm_pilot.py`，commit `aa18aa4`）仅支持经过约束检查的**闭壳层单重态、单产物**体系。原因是此前核查的 pyGSM xTB 后端未正确传递未配对电子数，不能直接推广到开壳层体系。

**第一代 GSM 的范围因此冻结为闭壳层单重态。** 开壳层 [3+2] 边继续走 PEB / DFT 路径，并在报告中标注 `gsm_unsupported_spin`，不得静默降级为"GSM 失败"。

---

## 4. 驻点优化、频率与 Hessian 计算提速

### 4.1 TS 优化分级预算 [拟议]

**现状问题 [现状]：** `rph_core/v5/planning/executor.py` 的 `_execute_ts_opt` 把最大优化步数强制提升到至少 200 步（`max(int(options_max_cycles), 200)`），并强制 `initial_hessian="calculate"`。对已经具有较好 GSM 初猜的体系，统一 200 步预算不经济。

建议改为分级预算：

| 计算阶段 | 初始预算 | 处理方式 |
|---|---|---|
| 第一轮 OptTS | 50 步 | 优先使用 GSM 初猜 |
| 第二轮 OptTS | 100 步 | 从已有几何及 Hessian 继续 |
| 第三轮 OptTS | 200 步 | 特殊困难体系 |
| 持续失败 | 终止或升级 | 更换初猜、PEB 或 DFT |

如果优化明显沿错误方向移动，应提前停止，而不是等待 200 步耗尽。主要提前停止信号：

- 成断键方向明显偏离（形成键距离增大而非缩短）；
- 目标反应模式丢失（虚频方向不再含目标成断键）；
- 化学拓扑异常变化（新键/断键集合与反应边不符）；
- 优化长期无改善（能量与梯度模长连续 N 步下降小于阈值）。

> [待决] 第一轮 50 步的默认值需要在 row_013/row_034/row_039 上回归；若首轮成功率下降超过 5 个百分点，回到 100 步。

### 4.2 Hessian 优化与复用

#### 4.2.1 Hessian 资产的生命周期

```text
GSM 路径            已有梯度与近似曲率 -> 构造初始曲率信息 (P1)
GFN2 OptTS          低级别 Hessian     -> 作为 L2 优化初始 Hessian
DFT OptTS + Freq    最终 DFT Hessian    -> 确认鞍点并供 IRC 使用
DFT IRC             读取已有 Hessian    -> 避免重新计算
```

具体执行策略：

| Hessian 类型 | 优化方法 |
|---|---|
| L3 初始 Hessian | 首轮保留完整计算，增加 Hybrid Hessian 对照（P1） |
| L3 最终 Hessian | 保留，确认一阶鞍点 |
| L2 初始 Hessian | **优先读取 L3 Hessian** |
| L2 最终 Hessian | 在最终 DFT 几何上重新计算 |
| IRC Hessian | 读取同方法、同几何的最终 Hessian |
| GSM 近似 Hessian | P1 研究任务，不阻塞主流程 |

ORCA 官方支持低理论级别 Hessian 作为优化初猜，以及 Hybrid Hessian（仅对选定原子计算精确部分、其余使用模型近似），特别适合 [3+2] 环加成的 5 个核心反应原子及其必要近邻。

**必须明确的红线 [裁决]：** 局部或低级别 Hessian **可以作为高级别优化初猜，不能作为最终高级别鞍点的验证证据**。最终鞍点必须由同方法、同几何的完整频率确认。

#### 4.2.2 现状 [现状]

- `qc_asset.v1` 已记录频率与梯度证据（`evidence.frequencies_cm1`、梯度残差字段），资产文件列表含输出文件哈希。
- **TS→频率复用已实现**：独立 `frequency` obligation 在同几何条件下直接复用 `ts_opt` 谱，证据写 `reused_from: ts_opt`（`executor.py:1129-1170`）。
- **TS→IRC Hessian 复用已实现**：`_run_irc` 复制 TS `.hess` 为 `init.hess` 并 `InitHess read`，缺失时回退 `calc_anfreq`（`executor.py:1988-2011`）。
- IRC 端点校验已存在（`irc.endpoint_identity = graph_reactants_products`）。
- **仍未实现**：以物理身份跨级别检索并复用 Hessian（`cache_key` 含 `level`/`profile_id`）；L2 仍按自身 `peb_scan` 结果重新播种（§7.2）；OPT 角色的初始 Hessian 没有跨阶段复用。

### 4.3 删除重复频率与 IRC 初始化计算

RPH-C 已具有部分复用机制（TS→频率、TS→IRC Hessian 均已实现，见 §4.2.2 [现状]），因此不应全部重新开发。需要完善的是：

| 场景 | 处理策略 |
|---|---|
| OptTS 已产生最终频率 | 独立 Freq obligation 复用已有结果 |
| OPT 与 Freq 使用同一方法 | 复用输出、轨道与几何 |
| IRC 已有最终 Hessian | 直接读取 |
| 程序重启 | 从持久化资产恢复 |
| 理论级别改变 | 仅复用允许作为初猜的资产 |
| 几何哈希不一致 | 不直接复用最终频率 |

如果一个 100 原子体系已经产生有效 Hessian，就不应仅仅因为任务重启或进入另一个逻辑模块而重新计算。

### 4.4 提高 TS 验证的实际化学正确性 [裁决]

**现状问题 [现状]：** 现有代码把"恰好一个虚频"作为 `ts_mode_valid`（`executor.py` 中多处 `ts_mode_valid = len(imaginary) == 1`），这不足以证明它是目标化学反应的 TS。

建议增加振动方向与反应中心坐标的投影：

$$
s_{\mathrm{mode}} = \frac{\left|\mathbf v_{\mathrm{imag}} \cdot \mathbf v_{\mathrm{rxn}}\right|}{\|\mathbf v_{\mathrm{imag}}\|\,\|\mathbf v_{\mathrm{rxn}}\|}
$$

计算时必须统一坐标体系与质量加权约定（建议：质量加权直角坐标，XYZ 顺序与资产一致）。

第一代质量验证（P0）：

1. 恰好一个有意义的虚频（排除软模与数值噪声，建议 |ν| > 50 cm⁻¹ 且不属于转动/平动污染）；
2. 虚频振动方向包含目标成断键变化（`s_mode` 超过阈值，建议 ≥ 0.3，[待决]）；
3. 正负方向短程松弛能够恢复目标化学拓扑（形成键形成/断裂键断开）；
4. 正式机理校准体系执行完整 IRC。

**短程端点松弛只能作为低成本连接性验证，不应标记为完整 IRC**（资产字段必须区分 `short_relaxation` 与 `irc`）。

这一优化的实际意义不是增加计算，而是**避免错误 TS 进入昂贵的 DFT 精修阶段**。

---

## 5. 重新冻结 L4–L1 多保真计算协议

### 5.1 推荐理论级别

| 计算类型 | L4 | L3 | L2 | L1 |
|---|---|---|---|---|
| 构象搜索 | GFN-FF | 复用 | 复用 | 复用 |
| 构象精修 | GFN2 | 复用 | 按需 | 按需 |
| 路径搜索 | — | SE-GSM/GFN2 | 复用 | 复用 |
| R/INT/P OPT | GFN2 | GFN2 补算 | B97-3c | ωB97X-D4 |
| TS OPT | — | GFN2 | B97-3c | ωB97X-D4 |
| Freq | 按需 | TS 及必要 INT | B97-3c | 按需 |
| 主能量 SP | GFN2 | r²SCAN-3c | ωB97X-3c 候选 | revDSD-PBEP86-D4 |
| IRC | — | 低级别连接性验证 | 完整 IRC | 按需 |
| 计算范围 | 全量 | 核心反应路径 | 选择性 | 锚点 |

L2 第一阶段仍保持原有 B97-3c 几何优化协议，**从而减少一次性修改过多计算变量造成的评测混淆**。随后再比较：

```text
ωB97X-3c // B97-3c          (低成本候选)
vs
ωB97M-V / def2-TZVPP // B97-3c   (当前昂贵方案)
```

如果较低成本方法能提供足够可靠的相对能垒与竞争路径排序，就可以减少昂贵的大基组单点计算。ωB97X-3c 原始工作采用优化双 ζ 基组与长程校正杂化泛函，是值得验证的低成本杂化 DFT 方案（§13 文献 11）。

**现状对照 [现状]：** `config/defaults.yaml` 当前 L3 = ORCA XTB2 OptTS/NumFreq + r²SCAN-3c EnGrad/SP；L2 = B97-3c Opt/OptTS/Freq + IRC + `single_point_bridge`；L1 = ωB97X-D4 + revDSD-PBEP86-D4（批处理默认不含 L1）。V5.1 的变更点是：L3 路径搜索由 PEB 换成 SE-GSM、L2 继承 L3 TS、L4 采样换 GFN-FF、去 HF-3c。

### 5.2 L3 采用统一的本征能量参考 [裁决]

全量核心反应首先使用：

$$
E_{\mathrm{L3}} = E_{\mathrm{r^2SCAN\text{-}3c}}\left(\mathbf X_{\mathrm{GFN2}}\right)
$$

从而获得统一的电子活化能与电子反应能：

$$
\Delta E^{\ddagger} = E(\mathrm{TS}) - \sum_i E(R_i)
\qquad
\Delta E_{\mathrm{rxn}} = \sum_i E(P_i) - \sum_i E(R_i)
$$

对分子间环加成，**必须将所有独立反应物纳入参考能量**，不能仅使用预反应复合物能量。

对逆向 GSM 找到的局部反应物构象，需要区分：

| 能量类型 | 科学意义 |
|---|---|
| $E(R_{\mathrm{path}})$ | 当前路径连接的局部反应物盆地 |
| $E(R_{\mathrm{ref}})$ | 独立反应物系综参考能 |
| $E(\mathrm{TS}) - E(R_{\mathrm{path}})$ | 局部能垒 |
| $E(\mathrm{TS}) - E(R_{\mathrm{ref}})$ | 相对于统一反应物参考的本征能垒 |

因此，**反应物系综仍然需要计算**，只是不再成为 GSM 启动的前置依赖，可以与产物路径计算并行进行。

> 资产要求：每个 TS 资产必须同时记录 `barrier_local` 与 `barrier_intrinsic`（以及所用参考），不得只写一个"能垒"字段。

### 5.3 优化 r²SCAN-3c EnGrad [拟议]

目前 L3 的单点任务包含 EnGrad。建议开展一次简单消融：

| 协议 | 用途 |
|---|---|
| r²SCAN-3c SP | 能量、电荷及轨道描述符 |
| r²SCAN-3c EnGrad | 额外获得 DFT 梯度残差 |
| r²SCAN-3c OPT | 实际高级别几何精修 |

决策规则：

- 若梯度残差能够预测低级别结构的 DFT 精修误差（与 L2 几何偏差相关），保留作为多保真度升级依据；
- 若对下游模型及质量分流无显著价值，将全量 EnGrad 降为普通 SP。

r²SCAN-3c 原始 Benchmark 已证明其在热化学、构象及非共价相互作用中的综合性能与成本优势，但具体环加成能垒仍需 RPH 自身校准（§13 文献 10）。

### 5.4 L2/L1 选择性计算 [裁决]

| 层级 | 初始覆盖率 | 统计口径 |
|---|---|---|
| L4 · 分子系综 | 100% | 按必要物种统计 |
| L3 · 核心反应路径 | 100% | 按核心反应边统计 |
| L2 · DFT 校准 | 10% | 按核心反应边，另需覆盖异常体系 |
| L1 · 高精度锚点 | 1% | 按核心反应边 |

L2 主要针对：

| 升级条件 | 处理策略 |
|---|---|
| GFN2 TS 搜索失败 | DFT OptTS |
| 目标虚频不明确 | DFT 模式确认 |
| 疑似分步机理 | DFT OPT/TS/IRC |
| RR/DR 路径能量接近 | 竞争路径同步升级 |
| 低级别与 DFT SP 分歧大 | DFT 几何精修 |
| 新反应类别 | 分层抽样 |
| 普通成功体系 | 随机抽样校准 |
| Phorbol 等核心研究体系 | 完整高级别研究 |

**禁止混级 [裁决]：** 批量模型训练优先使用覆盖一致的 L3 特征。**不得将部分样本的 L2 能量静默混入 L3 特征列**，造成不同理论级别的混杂。若必须混用，需新增 `theory_level` 特征列并在训练中显式分层。

---

## 6. 充分利用每一次计算获得的描述符

RPH-C 的定位不是单纯的自动量化计算工具，而是 RPH 的本征物理信息生产模块。因此应建立明确映射：

```text
QC Calculation  ->  Scientific Asset  ->  Descriptor
```

### 6.1 F1：电子结构描述符

| 描述符 | 来源 | 优先级 | 现状 |
|---|---|---|---|
| HOMO、LUMO | GFN2 / DFT SP | P0 | 已有 `F1.homo_hartree`、`F1.lumo_hartree` [现状] |
| HOMO–LUMO gap | 原始轨道数据 | P0 | 已有 `F1.homo_lumo_gap_hartree` [现状] |
| 反应中心逐原子电荷 | GFN2 / DFT | P0 | 现有 `F1.center_charge_e` 为求和值，**逐原子待加** |
| 反应中心 Wiberg/Mayer 键级 | 原始电子结构数据 | P0 | 已有 `F1.center_bond_order`（平均），**需拆分定义** |
| 偶极矩 | GFN2 / DFT | P0 | **待加** |
| 局部配位数 | GFN2 或几何 | P0 | **待加** |
| 双向 FMO 能隙 | 轨道能组合 | P0 | **待加** |
| 化学硬度代理 | 轨道能组合 | P0 | **待加** |
| 亲电指数代理 | 轨道能组合 | P0 | **待加** |
| Fukui 函数 | 额外带电态 SP | P1 | 未实现 |
| NMR 屏蔽常数 | 额外响应性质计算 | P2 | 未实现 |

P0 应尽可能通过已有计算直接提取，不新增量子化学任务。

**术语纪律 [裁决]：** 不同电荷模型和键级定义必须保留独立字段，**不能直接把 Wiberg 与 Mayer 键级视为相同物理量**（`bond_order_definition` 字段）。

### 6.2 F2：构象与预组织描述符

| 描述符 | 科学意义 | 现状 |
|---|---|---|
| 独立构象盆地数量 | 构象空间复杂性 | 部分（`n_valid_conformers`） |
| 相对能量跨度 | 构象能量分布 | 已有 `F2.relative_energy_span_kcal` |
| 有效构象数量 | 系综集中程度 | **待加** |
| 反应中心距离分布 | 几何预组织 | 已有 min/mean |
| 反应中心角度分布 | 反应取向 | 已有 mean |
| 关键二面角分布 | 局部柔性 | **待加** |
| 反应有效构象比例 | 采样几何命中率 | 已有 `F2.hit_ratio` |
| 最低预组织能 | 进入反应构象的能量代价 | 已有 `F2.preorganization_energy_kcal` |
| 电子能加权预组织比例 | 构象可达性代理 | **待加** |
| 电子能加权预组织能 | 统计物理代理 | **待加** |

固定参考温度 $T_0 = 298.15\ \mathrm{K}$，定义：

$$
w_i^{(E)} = \frac{e^{-(E_i - E_{\min})/RT_0}}{\sum_j e^{-(E_j - E_{\min})/RT_0}}
$$

$$
P_{\mathrm{preorg}}^{(E)} = \sum_{i \in \Omega_{\mathrm{rxn}}} w_i^{(E)}
\qquad
G_{\mathrm{preorg}}^{(E)} = -RT_0 \ln P_{\mathrm{preorg}}^{(E)}
$$

注意：这只是**基于有限电子能系综的代理量，不是严格的热力学自由能**。实际反应温度、溶剂与实验条件仍由后续条件残差模块（RPH-M）处理。

### 6.3 F3：反应路径及 TS 描述符

GSM 接入后，RPH 将拥有比 PEB 更丰富的路径信息：

| 描述符 | 来源 | 额外计算 | 现状 |
|---|---|---|---|
| 电子活化能 | R/TS SP | 已包含 | 已有 `F3.delta_e_barrier_kcal` |
| 电子反应能 | R/P SP | 已包含 | 已有 `F3.reaction_energy_kcal` |
| TS 成键距离 | TS 几何 | 无 | 已有 |
| 成键异步性 | TS 几何 | 无 | 已有 `F3.ts_asynchronicity_angstrom` |
| TS 反应中心键级 | TS SP | 已包含 | F1 已有，F3 待加 |
| TS 电荷转移代理 | R/TS SP | 已包含 | **待加** |
| 路径能量峰值 | GSM 节点 | 无 | **待加** |
| 路径峰宽 | GSM 节点 | 无 | **待加** |
| 路径最大斜率 | GSM 节点 | 无 | **待加** |
| 旁观骨架重组 | GSM 节点 | 无 | **待加** |
| 局部曲率代理 | GSM 梯度 | 视资产输出 | **待加** |
| 畸变能 | 片段 SP | 少量 | P1 |
| 相互作用能 | 片段 SP | 少量 | P1 |

统一反应坐标 [裁决]——使 PEB、GSM 和未来 PES2TS 生成的路径均可分析。对两根形成键：

$$
q_i = \frac{d_i^{R} - d_i}{d_i^{R} - d_i^{P}}
\qquad
q = \frac{q_1 + q_2}{2}
\qquad
A(q) = \left| q_1 - q_2 \right|
$$

- **逆向 GSM 产生的节点在进入描述符分析前，必须统一转换为正向反应坐标**（`q` 从反应物 0 到产物 1）。
- 所有路径能量应使用**无偏置电子能**，并记录能量单位与零点参照。
- 对不同节点分辨率的路径，需要统一重采样规则（建议：按 `q` 等间距重采样到固定点数，记录原始节点数与重采样参数）。

### 6.4 F4：竞争路径描述符

| 描述符 | 科学意义 | 现状 |
|---|---|---|
| $\Delta\Delta E^{\ddagger}$ | 竞争路径能垒差 | 已有 `F4.delta_delta_e_barrier_kcal` |
| $\Delta\Delta E_{\mathrm{rxn}}$ | 反应热力学差异 | 已有 `F4.delta_delta_reaction_energy_kcal` |
| $\Delta\Delta E_{\mathrm{preorg}}$ | 预组织差异 | **待加** |
| TS 几何异步性差异 | 路径结构差异 | **待加** |
| 畸变能差异 | 空间与结构张力 | P1 |
| 相互作用能差异 | 电子相互作用 | P1 |

对有 DR 或 RR 的反应，**所有已审批的主要竞争路径应采用一致的计算协议及参考能量**，否则差值为伪信号。

### 6.5 优先引入畸变/相互作用分析（P1）[拟议]

该计算与 [3+2] 环加成化学机制高度相关：

$$
\Delta E^{\ddagger} = \Delta E_{\mathrm{dist}} + \Delta E_{\mathrm{int}}
$$

对分子间环加成，在已有 R、TS 能量基础上，仅增加两个 TS 畸变片段的单点计算即可构造这组描述符。Ess 与 Houk 在 2007、2008 年的 JACS 工作已系统论证畸变能与相互作用能对 1,3-偶极环加成活性的解释价值（§13 文献 13）。

**分子内反应不直接切断连接链套用公式**，应首先使用预组织能、完整分子限制性变形能以及局部结构特征。

### 6.6 特征契约的扩展纪律 [裁决]

- 新描述符一律以 `feature_id` 长表行扩展，不改变三张 parquet 的列结构；
- `FEATURE_VERSION` 必须升位（当前 `f1.2.0` [现状]）；
- 每个新描述符必须声明：单位、来源资产、缺失原因码（`reason`）、计算它是否新增量子化学任务；
- 不同理论级别的同一描述符不得共用一列。

---

## 7. 计算工程层优化

科学算法确定后，工程层还有较大提速空间。

### 7.1 跨理论级别复用：计算资产身份 vs 溯源

**现状问题 [现状]：** 任务缓存 `cache_key` 包含 `level` 与 `profile_id`（`rph_core/v5/planning/obligations.py`），导致物理上相同的计算在不同层级下难以直接复用；`job_state.sqlite` 以 `job_key` 为唯一键，`level`/`profile_id` 是行内字段。

建议保留现有 obligation 体系，仅增加**计算资产身份**：

```yaml
calculation_identity:
  geometry_sha256: ...
  atom_order_hash: ...
  charge: ...
  multiplicity: ...
  engine: ...
  engine_version: ...
  method: ...
  basis: ...
  solvent: ...
  task: ...
  numerical_settings: ...
```

计算资产身份由真正决定计算结果的物理和数值参数构成。而下列信息主要用于溯源：

```yaml
provenance:
  reaction_id: ...
  graph_id: ...
  pathway_id: ...
  level: ...
  profile_id: ...
  obligation_id: ...
```

对 GSM 等路径任务，缓存身份还需要包含起始构象、逆向驱动坐标、搜索参数与相关原子映射。

这样，不同反应中重复出现的化学物种，在输入及计算协议一致的情况下，可以复用已有量化资产。

**不建议立即大规模重写现有 SQLite 台账 [裁决]**，只需在已有框架上增加物理资产复用能力：新增身份索引表/视图，`job_key` 语义不变，复用命中写新 `job_attempts` 行并标注 `reused_from`。

### 7.2 跨层级几何继承 [裁决]

| 当前流程 | V5.1 |
|---|---|
| L3 PEB | L3 SE-GSM |
| L3 OptTS | L3 OptTS |
| L2 再次 PEB | **继承 TS + Hessian** |
| L2 OptTS | L2 OptTS |

只有当 L3 结构在高级别势能面上无法维持正确反应模式时，才重新搜索路径。

**这应是本轮最先完成的工程优化之一**，因为它不需要等待 GSM Benchmark 结束。L2 的 `peb_scan` obligation 改为可选（默认不生成），并把 L3 TS 几何 + Hessian 作为 L2 OptTS 的显式依赖。

### 7.3 优化 pyGSM 的 xTB 调用方式

此前源码检查发现，pyGSM 的 `xTB_lot` 在每次计算时重新创建 Calculator。

| 优化措施 | 优先级 |
|---|---|
| 单次计算同时获取能量与梯度 | P0，核查现有缓存避免重复 |
| 保存每个节点已有能量及梯度 | P0 |
| 按节点复用 Calculator | P1 |
| 更新坐标而不重新创建计算器 | P1 |
| 复用电子结构初猜 | P1 |
| 并行优化独立节点 | P1 |
| 自研 C++/CUDA GSM | 暂不开发 |

Calculator 和 SCF 状态的持久化应通过**同几何能量、梯度一致性测试**后启用，避免引入跨节点状态污染。

### 7.4 优化 CPU 分配

目前 V5 资源配置为 `total_cores: 20`、`cores_per_worker: 20`、`max_workers: 1` [现状]，即单任务占用全部 20 核。

建议改为按计算类型分配：

| 任务 | 单任务建议核数 | 调度方式 |
|---|---|---|
| CREST/GFN-FF | 8–20 | 单任务内部并行 |
| GFN2 构象 OPT | 1–4 | 大量独立任务 |
| SE-GSM | 2–4 | 多路径或节点并行 |
| GFN2 SP | 1–2 | 高吞吐批处理 |
| GFN2 OptTS/Freq | 4–8 | 有限并行 |
| DFT SP | 4–10 | 按分子大小 |
| DFT OptTS/Freq | 10–20 | 单任务资源优先 |

这些是 20 核工作站上的起始配置，需要进行核时扫描后决定最优值。

**Worker 分配示例（示意）：** 总核数 36，单任务 1–2 核时可并行 9 个 Worker，占满 36 核。

**限制 [裁决]：** 实际并发数量还受到内存与 BLAS/OpenMP 嵌套线程限制。必须设置 `OMP_NUM_THREADS`/`MKL_NUM_THREADS` 与 `%pal`/`maxcore` 一致，否则出现超订。最终目标是**最大化每日完成的正确反应边数量**，而非最大化单个任务使用的 CPU 数量。

### 7.5 任务耗时与核时统计 [拟议]

现有 `qc_asset.v1` 记录能量、频率、文件哈希与来源。真实资产已记录 `wall_time_s`（`executor.py:2492`），但缺少统一的 `cpu_core_hours`，且 dry-run 资产没有耗时字段。V5.1 要求：

| 字段 | 含义 |
|---|---|
| `wall_time_s` | 单任务墙钟耗时 |
| `cpu_core_hours` | 核数 × 墙钟 |
| `queue_wait_s` | 排队时间（若有） |
| `gradient_calls` | 路径任务的真实梯度调用次数 |
| `attempt_index` | 同 obligation 的重试序号 |

统计口径必须能算出 `C_valid_TS`（§9.4），包括失败任务的消耗。

---

## 8. 代码修改方案

现有架构不需要推倒重来。建议只增加两个核心算法模块（GSM 接口、构象策略），其余部分尽可能复用现有代码。

### 8.1 推荐代码结构

```text
rph_core/
├── utils/
│   ├── qc_interface.py            # 支持 CREST/GFN-FF，不再硬编码 GFN2
│   ├── qc_jobs.py                 # GSM 任务路由
│   └── gsm_interface.py           # NEW  pyGSM 子进程边界
└── v5/planning/
    ├── profiles.py                # 新理论级别及计算协议
    ├── obligations.py             # GSM 任务、跨级依赖、资产身份
    ├── executor.py                # GSM 分派、失败回退、TS 继承
    ├── assets.py                  # 保存路径节点、Hessian、梯度及溯源
    ├── store.py                   # 缓存与恢复能力
    ├── runner.py                  # 按任务类型分配计算资源
    ├── conformer_policy.py        # NEW  多样性筛选、递增预算、去重
    ├── path_assets.py             # NEW  ReactionPathAsset 构建/校验
    └── ts_seed.py                 # 通用 TS 初猜选择与质量判断

rph_features/
├── specs.py                       # 描述符目录与版本
├── conformal.py                   # F2
└── path_features.py               # NEW/扩展  F3 路径曲线描述符

scripts/v5/
└── reverse_gsm_pilot.py           # 已提交（实验入口，AA18AA4）

config/
└── defaults.yaml                  # v5.* 新增键
```

> 新增文件名为建议，不要求队友机械照搬；**若仓库已有对应工具，应优先扩展现有模块**。例如路径资产完全可以并入 `assets.py`，只要保持 §8.4 的字段契约。

### 8.2 各模块修改职责

| 文件 | 主要修改内容 | 现状 |
|---|---|---|
| `qc_interface.py` | 支持 CREST/GFN-FF（gfn level -1 / `--gff`），不再硬编码 GFN2 | CREST 仅支持 GFN0/1/2 [现状] |
| `conformer_policy.py` | 多样性筛选、递增精修预算、构象去重 | 不存在（现有为固定窗口 + dedup） |
| `gsm_interface.py` | pyGSM/GFN2、逆向坐标、路径输出、梯度计数 | 仅 `scripts/v5/reverse_gsm_pilot.py` [现状] |
| `profiles.py` | 新理论级别及计算协议（L4 GFN-FF、L3 SE-GSM） | 已有四级 job plan [现状] |
| `obligations.py` | GSM 任务、跨级依赖、资产身份 | 需新增 `gsm_path` 任务与 L3→L2 依赖 |
| `executor.py` | GSM 分派、失败回退、TS 继承、分级 OptTS 预算 | 强制 ≥200 步 + `initial_hessian=calculate` [现状] |
| `assets.py` | 保存路径节点、Hessian、梯度及溯源 | 保存驻点资产，无路径资产 [现状] |
| `store.py` | 完善缓存与恢复能力（物理身份索引） | `job_key` 含 level/profile_id [现状] |
| `runner.py` | 按任务类型分配计算资源 | 20 核单 worker [现状] |
| `ts_seed.py` | 通用 TS 初猜选择与质量判断 | 已有 energy_peak / knee_shift [现状] |
| `rph_features/` | 扩展 F1–F4 描述符 | `f1.2.0`，F1/F2/F3/F4 基础字段 [现状] |

**契约与 dry-run 资产同步 [裁决]：** 新增 GSM 任务不得被错误识别为 PEB 任务；dry-run 生成的模拟路径/频率必须带 `synthetic: true` 与独立的断言，**不能让模拟数据通过真实量化质量验收**。

### 8.3 配置变更清单 [拟议]

新增或修改 `v5:` 下的键（V4 `theory.*` 不动）：

```yaml
v5:
  conformer:                     # NEW (v5.planning.conformer 保留兼容)
    engine: crest
    potential: gfnff             # gfn0 | gfn1 | gfn2 | gfnff
    initial_energy_window_kcal: 15.0
    refine_budget: 256
    refine_budget_hard: 512
    final_energy_window_kcal: 8.0
    rmsd_threshold_angstrom: 0.5
    adaptive:
      enabled: false             # P1
      stop_delta_kcal: 0.3
      stop_consecutive_batches: 2
      batches: [64, 128, 256, 512, 1024]

  pathway:                       # NEW  [注意] 不要命名为 path_search：该键名在
                                 # tests/test_v4_no_legacy_runtime.py 的 V4 禁用键表里
                                 # 且该测试递归扫描整份 defaults.yaml（见 §14.3-2）
    primary: reverse_se_gsm
    fallback: peb
    direction: product_to_reactants
    gsm:
      backend: pygsm
      method: GFN2-xTB
      coordinate_type: DLC
      num_nodes: 12
      max_gsm_iters: 20
      max_opt_steps: 8
      only_climb: true
      timeout_seconds: 1800
      max_gradient_calls: 4000   # [待决] 真实预算上限
      initial_product_conformers: 1
      max_product_conformers: 3

  ts_opt:                        # NEW
    budgets: [50, 100, 200]
    early_stop:
      forming_bond_drift_angstrom: 0.8
      min_mode_projection: 0.3
      no_improvement_steps: 15

  ts_validation:                 # NEW
    min_abs_imaginary_cm1: 50.0
    min_mode_projection: 0.3
    require_endpoint_topology: true

  resources:
    by_task:                     # NEW，替代单一 cores_per_worker
      conformer_search: 16
      conformer_opt: 2
      gsm: 4
      xtb_sp: 1
      ts_opt_freq: 6
      dft_sp: 8
      dft_ts_freq: 16
```

**约束：** 任何新键必须有默认值、必须被 `test_v5_*` 覆盖、必须出现在 [`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md) 的配置说明中。

### 8.4 GSM 统一输出契约：`ReactionPathAsset`

建议新增路径资产（**与驻点资产分离**）：

| 字段 | 内容 |
|---|---|
| `schema_version` | `reaction_path_asset.v1` |
| `path_id` | 路径唯一标识 |
| `step_id` | 对应反应图基元步骤 |
| `engine` | `pygsm` / `peb` / `pes2ts` |
| `method` | 能量及梯度理论级别 |
| `direction` | `forward` / `reverse` |
| `atom_uids` | 路径固定原子序（AtomUID） |
| `xyz_index_map` | AtomUID → 1-based XYZ 索引映射 |
| `start_geometry` | 单端起始结构（含 sha256） |
| `driving_coordinates` | 成断键驱动坐标（逆向 BREAK/ADD） |
| `path_nodes` | 节点几何及能量（含每节点梯度文件） |
| `gradient_files` | 已产生的节点梯度 |
| `ts_candidates` | TS 初猜集合（节点索引 + 能量） |
| `intermediate_candidates` | 中间体候选 |
| `endpoint_geometry` | 生成的末端结构 |
| `convergence_status` | `converged` / `incomplete` / `failed` / `timeout` |
| `gradient_calls` | 实际梯度调用次数 |
| `wall_time_s` | 实际运行耗时 |
| `cpu_core_hours` | 计算资源消耗 |
| `validation_status` | 化学连接性验证结果 |

**状态语义 [裁决]：** 数据层面必须明确区分四类对象——**路径候选**、**已收敛路径**、**已验证 TS**、**已验证中间体**。`convergence_status=converged` 不等于 `validation_status=ts_validated`。

这样未来 PES2TS 成熟后，可以在不修改 RPH-F 特征结构的前提下替换底层路径搜索引擎。

### 8.5 质量门与模拟数据的隔离 [裁决]

- `synthetic: true` 的资产不得进入 `verified` 计数，也不得被 `rph-f` 当作真实来源（现有 F1 已按优先级选择来源，需新增 synthetic 排除）。
- GSM 路径资产必须由**真实梯度调用**产生；无真实梯度时只能生成 `status=failed, error=no_real_backend`。
- 任何"路径已收敛"的断言必须附节点数与梯度次数，否则视为未验证。

---

## 9. Benchmark 与验收方案

### 9.1 第一阶段：复用已有困难分子

不立即启动数百条反应的大规模测试。优先复用已经具有计算历史的物种与反应，包括 `row_013`、`row_034`、`row_039` 等此前出现过计算长尾或 TS 初猜问题的体系。

第一轮建议选择约 20–30 条反应边：

| 测试类别 | 建议数量 |
|---|---|
| 普通分子间环加成 | 5 |
| 普通分子内环加成 | 5 |
| 高柔性及大分子体系 | 5 |
| 高度异步环加成 | 5 |
| 复杂 RR/DR 或分步候选 | 5 |
| **合计** | **25** |

类别允许重叠，最终以实际已有资产选择为准。

### 9.2 构象 Benchmark

| 编号 | 计算协议 | 验证目标 |
|---|---|---|
| C00 | 原始 CREST/GFN2 | 历史参考 |
| C01 | CREST/GFN-FF + 全候选 GFN2 OPT | 新采样基准 |
| C02 | C01 + 128 候选限制 | 极限降本 |
| C03 | C01 + 256 候选限制 | 成本与覆盖平衡 |
| C04 | 自适应 64→512 | 推荐生产协议 |
| C05 | C04 + 热化学校准 | 验证信息损失 |

不必对所有样本重复执行所有昂贵参考臂，可以复用历史结果，并将新发现的低能盆地合并形成共同参考系综。

### 9.3 GSM Benchmark

| 编号 | 计算协议 | 验证目标 |
|---|---|---|
| P00 | 当前 V5 PEB 实际协议 | 真实基准 |
| P01 | 旧版逆向 PEB | **区分搜索方向贡献** |
| P02 | Reverse SE-GSM Growth | 最低成本候选 |
| P03 | Reverse SE-GSM + CI | **主推荐方案** |
| P04 | 完整 Reverse SE-GSM | 路径质量参考 |
| P05 | P03 + 多产物构象及 PEB 回退 | 真实生产策略 |

**P01 必须保留**，否则无法判断性能提高究竟来自产物驱动，还是来自 GSM 算法本身。所有测试组应使用一致的最终 OptTS、Freq 及端点验证方法。

> **[现状] 注意：** `main` 的 PEB 默认已是 `product_first`（`scan_direction.py`），并带"峰位于窗口内部 + 能垒 ≥ 1 kcal/mol"的剖面校验。因此 P01"旧版逆向 PEB"必须**显式固定为历史协议**（或显式标注为 `substrate_first` 对照），否则 P00 与 P01 会退化成同一条协议。
>
> 另注：当前 PEB 的 TS 种子恒取能量峰，`ts_seed_policy` 尚未接通（§14.3-7），所以 P00 的复现描述必须写明"energy_peak 种子"，不能照抄配置项。

### 9.4 必须记录的评价指标

| 指标 | 验收要求 |
|---|---|
| 正确拓扑与立体化学 | 接受资产 100% 通过 |
| 低能构象盆地召回率 | 建议 ≥ 90% |
| 预组织能中位偏差 | 建议 ≤ 0.5 kcal/mol |
| TS 初猜反应中心 RMSD | 优于 PEB |
| TS 初猜梯度残差 | 优于 PEB |
| OptTS 平均迭代次数 | 目标降低 30% 以上 |
| 正确 TS 成功率 | 不低于原流程 |
| 路径连接性 | 无静默错配 |
| 每个正确 TS 的 CPU 核时 | 目标降低 30% 以上 |
| L3/L2 能垒秩相关 | 建议 ≥ 0.85 |
| RR/DR 排序一致率 | 建议 ≥ 90% |
| 缓存复用 | 无重复、无错误命中 |
| 失败任务 | 全部保留证据 |

这些是首轮建议验收指标，而不是已经证明可达到的数值。

最核心的综合指标：

$$
\boxed{
C_{\mathrm{valid\ TS}} =
\frac{\text{全部成功及失败计算消耗的 CPU 核时}}{\text{正确验证的 TS 数量}}
}
$$

该指标可以防止某种方法通过快速放弃困难分子制造虚假加速。**报告必须同时给出分子级明细**，否则均值会掩盖长尾。

### 9.5 外部 Benchmark

建议引入 Stuyver 和 Coley 于 2023 年发布的 [3+2] 环加成数据集：

| 项目 | 数值 |
|---|---|
| 已成功计算的反应剖面 | 5,269 |
| 原始候选反应 | 5,974 |

- 论文：[Reaction profiles for quantum chemistry-computed [3+2] cycloaddition reactions](https://doi.org/10.1038/s41597-023-01977-8)
- 数据仓库：[coleygroup/dipolar_cycloaddition_dataset](https://github.com/coleygroup/dipolar_cycloaddition_dataset)

**口径纪律 [裁决]：** 该数据集的主要标签是**计算活化自由能与反应自由能**，而非实验产率，**不能直接与 RPH 气相电子能混为同一个训练目标**。只能用于：TS 几何合理性对照、低级别方法泛化性评估、反应能量排序相关性。

---

## 10. 预期计算成本

### 10.1 以已有 68 原子体系为参考 [预算]

当前最新 GFN-FF 测试提供的成本基础（单侧）：

| 计算项目 | 当前耗时 |
|---|---|
| 底物 GFN-FF | 35 min |
| 底物精修 | 25 min（估算） |
| 产物 GFN-FF | 13 min（估算） |
| 产物精修 | 20 min（估算） |
| L4 合计 | 93 min |

在产物逆向 GSM 架构中，**不会取消产物构象搜索**；反应物系综也仍用于本征参考能与 F2 描述符。因此不能沿用正向 GSM 方案中"删除产物搜索"的节约数字。重新估算：

| 阶段 | 当前 GFN-FF + PEB | 优化后目标情景 |
|---|---|---|
| GFN-FF 搜索 | 48 min | 48 min |
| 构象后续精修 | 45 min | 15–30 min |
| 路径生成 | 30 min | 10–25 min |
| TS 精修、Freq、SP、验证 | 30 min | 15–30 min |
| **L4+L3 合计** | **153 min** | **88–133 min** |

其中 L3 当前耗时为假设，优化后数据仅代表预算情景，**非实测 Benchmark**。

### 10.2 全流程成本计算器 [预算]

真正决定万条级反应计算可行性的，是低成本 L4/L3 与选择性高级别计算的组合。

| 项目 | 数值 |
|---|---|
| 待计算反应边数量 | 10,000 |
| L2 覆盖率 | 10% |
| L1 覆盖率 | 1% |
| 原全量 L2 方案 | 105,500 h |
| 新多保真方案 | 29,667 h |
| 平均每反应边耗时 | 2.97 h |
| 综合预算压缩倍数 | 3.56× |

计算关系（可复核）：

- 平均每边 2.97 h = 29,667 h ÷ 10,000 边；
- 3.56× = 105,500 h ÷ 29,667 h；
- 单边 L4+L3 与 L2/L1 的单位成本输入为**方案假设值**，逐项拆分未在本仓库核算。

[待决] Wave 0 必须把计算器输入固化为一份可复现的表格（每层单边耗时、覆盖率、复用率），否则该预算不可审计。

**必须强调：** 即使单条反应计算成本已降到 2 h，对 1 万条反应而言仍是约 2 万累计任务小时。因此**跨反应共享物种、提高 CPU 并行吞吐量、避免全量高级别精修，与 GSM 本身同等重要**。

未计入：多通道重试、失败回退、缓存命中、并行调度效率、CPU 核数差异、内存瓶颈。

---

## 11. 多 Agent 并行开发方案

考虑目前主要是两人合作开发，建议拆分成四个相对独立的工作包，由两人分别负责，配合 Agent 并行完成具体代码。

### 11.1 Wave 0：冻结基线和计算契约（0.5–1 个开发日）

冻结内容：

1. 仓库基线 commit（`e9a77ea` 或其后继）与历史计算资产清单；
2. Benchmark 测试对象（25 条反应边清单 + 已有资产位置）；
3. 新旧计算协议参数（本方案 §2.2、§3.3、§5.1、§8.3）；
4. 资产契约（§8.4 `ReactionPathAsset` 字段与状态机）；
5. 验收指标与 `C_valid_TS` 统计口径（§9.4）。

**不要等待所有新算法实现后才定义验收标准。**

### 11.2 Wave 1：四个工作包并行开发

| 包 | 负责 Agent | 内容 | 独立交付 |
|---|---|---|---|
| A | Agent A · L4 | 接入 GFN-FF；候选几何去重；GFN2 自适应精修；F1/F2 原生数据输出 | 构象系综资产 |
| B | Agent B · L3 | 产物构象输入；逆向驱动坐标；有限弦优化及 CI；TS/INT 候选输出 | 反应路径资产 |
| C | Agent C · QC | 跨级别 TS 继承；Hessian 复用；频率去重；分级 OptTS 预算 | 多级量化资产 |
| D | Agent D · RPH-F | F1–F4 扩展；统一反应坐标；计算成本统计；化学质量门 | 特征与评测报告 |

四人工作包统一使用 Wave 0 冻结的输入输出契约，**不需要引入新的分布式系统**。

### 11.3 两人分工

| 负责人 | 主要工作 |
|---|---|
| 开发者 1 | Agent A + C：构象、量化后端及资产复用 |
| 开发者 2 | Agent B + D：GSM、反应路径及 Benchmark |

### 11.4 Wave 2：集成与真实计算

```text
GFN-FF
  -> GFN2 Ensemble
  -> Reverse SE-GSM
  -> OptTS / OPT / Freq
  -> r2SCAN-3c
  -> RPH-F
```

先用合成测试夹具验证任务依赖、失败状态及资产传递，再选取已有真实反应运行小规模端到端测试。集成顺序建议：**C（复用/继承）→ A（L4）→ B（GSM）→ D（特征）**，因为 C 的收益不依赖 GSM Benchmark。

### 11.5 Wave 3：Benchmark 与正式协议冻结

对比现有 PEB、精简 GSM、完整 GSM，并完成候选预算、线程分配和高低理论级别消融。**通过 Benchmark 后，才将新的 GSM 路径设为默认生产协议。**

### 11.6 建议开发周期（8 个开发日，非完工承诺）

| 日 | 主线 |
|---|---|
| D1 | Wave 0 契约冻结 |
| D2–D4 | Agent A / B / C / D 并行 |
| D5 | 集成（合成夹具） |
| D6–D7 | 真实反应端到端 + Benchmark |
| D8 | 协议冻结与文档回填 |

真实量化 Benchmark 耗时取决于样本及计算资源，**该排期不是实际完工承诺**。

---

## 12. P0 / P1 / P2 开发优先级

为避免项目再次陷入无限算法开发，冻结以下边界。当前进度基线：**0/23**（本方案冻结时尚未开始实现，全部条目待开发）。

### 12.1 P0 · 第一代必须实现（10 项）

| # | 任务 | 验收证据 |
|---|---|---|
| P0-1 | 正式接入 CREST/GFN-FF | 配置可切换 `gfnff`，`conformer_search` 资产记录势能面层级；同体系 GFN-FF 与 GFN2 采样的低能盆地召回率 ≥ 90% |
| P0-2 | GFN2 候选精修与去重 | 精修数量、去重前后数量、最终窗口写入资产；C03/C04 通过 |
| P0-3 | Reverse SE-GSM/GFN2 | `ReactionPathAsset` 落盘，`gradient_calls` 真实记录；P03 跑通 |
| P0-4 | 有限弦优化与 Climbing Image | 节点数、CI 标记与 TS 候选能量曲线可审计 |
| P0-5 | 正确 TS 及端点验证 | `s_mode` 与短程松弛/IRC 结果写入资产；错误 TS 不进入 L2 |
| P0-6 | L3→L2 几何继承 | L2 不再默认生成 `peb_scan`，OptTS 依赖 L3 TS + Hessian |
| P0-7 | Hessian/频率资产复用 | 在已有 TS→Freq、TS→IRC 复用之上，补齐跨级别与重启恢复复用；重复频率任务数为 0，复用命中记录 `reused_from` |
| P0-8 | F1–F4 基础描述符 | 新增字段入 `features.v1.json`，版本升位，缺失原因可追溯 |
| P0-9 | 任务耗时及核时统计 | 每个资产有 `wall_time_s` / `cpu_core_hours`；可算出 `C_valid_TS` |
| P0-10 | 真实端到端 Benchmark | 25 条边 × P00–P05 / C00–C05 报告，含失败证据 |

### 12.2 P1 · 完成 P0 后优化（8 项）

| # | 任务 | 触发条件 |
|---|---|---|
| P1-1 | 自适应构象精修停止 | 固定 256 预算的召回率已达标 |
| P1-2 | xTB Calculator 持久化 | 同几何能量/梯度一致性测试通过 |
| P1-3 | GSM 近似 Hessian 转换 | GSM 路径梯度已稳定落盘 |
| P1-4 | Hybrid Hessian | 完整 Hessian 成本成为瓶颈 |
| P1-5 | ωB97X-3c 替代测试 | L2 覆盖率达到 10% 且秩相关 ≥ 0.85 |
| P1-6 | 畸变/相互作用能 | 分子间边充足、片段 SP 成本可接受 |
| P1-7 | 多保真自动分流 | L3/L2 秩相关与分歧统计稳定 |
| P1-8 | 跨反应物种资产共享 | 物理身份索引与误命中审计通过 |

### 12.3 P2 · 暂不阻塞生产（5 项）

| # | 任务 |
|---|---|
| P2-1 | AvgFlow 重训 |
| P2-2 | 自研 CUDA 构象生成 |
| P2-3 | 完整全系综 DFT 热化学 |
| P2-4 | 高成本响应性质描述符（NMR 等） |
| P2-5 | PES2TS 替代 GSM |

**边界声明 [裁决]：** P2 项以独立研究任务推进，成熟后替换对应底层算子，**不得阻塞 Phorbol 研究的主线数据生产**。

---

## 13. 计算方法与文献依据

以下文献可作为 RPH-C 计算协议设计与未来论文 Methods 的基础。**方法文献证明算法基础的合理性；RPH 自身的 Benchmark 才负责证明我们提出的组合、简化和计算预算具有实际价值。**

| # | 方法与文献 | 对 RPH-C 的支撑 |
|---|---|---|
| 1 | Spicher & Grimme, *Angew. Chem.*, 2020. [GFN-FF](https://doi.org/10.1002/anie.202004239) | 快速结构优化、力场采样 |
| 2 | Bannwarth et al., *JCTC*, 2019. [GFN2-xTB](https://doi.org/10.1021/acs.jctc.8b01176) | 半经验势能面与电子性质 |
| 3 | Grimme et al., *Chem. Sci.*, 2021. [Molecular Entropies and Heat Capacities](https://doi.org/10.1039/D1SC00621E) | GFN-FF 构象采样加速 |
| 4 | Grimme et al., *JPCA*, 2021. [Efficient Structure Ensembles](https://doi.org/10.1021/acs.jpca.1c00971) | 分层构象精修 |
| 5 | *JCTC*, 2024. [RTCONF55-16K](https://doi.org/10.1021/acs.jctc.4c00565) | 经济化构象及自由能协议 |
| 6 | Zimmerman, *JCTC*, 2013. [Reliable TS Searches with GSM](https://doi.org/10.1021/ct400319w) | 弦优化及 TS 精修 |
| 7 | Zimmerman, *JCC*, 2015. [Single-Ended GSM](https://doi.org/10.1002/jcc.23833) | 单端反应路径生长 |
| 8 | *PCCP*, 2024. [QM/MM Growing String Method](https://doi.org/10.1039/D3CP05772K) | GSM 与限制性扫描比较（745 vs 627 梯度） |
| 9 | Grambow et al., *Scientific Data*, 2020. [Elementary Reaction Dataset](https://doi.org/10.1038/s41597-020-0460-4) | 大规模自动化反应路径计算 |
| 10 | Grimme et al., *JCP*, 2021. [r²SCAN-3c](https://doi.org/10.1063/5.0040021) | 低成本 DFT 参照 |
| 11 | *JCP*, 2023. [ωB97X-3c](https://doi.org/10.1063/5.0133026) | 低成本杂化 DFT |
| 12 | Grimme, *Chem. Eur. J.*, 2012. [mRRHO](https://doi.org/10.1002/chem.201200497) | 热化学校准 |
| 13 | Ess & Houk, *JACS*, 2007. [Distortion/Interaction](https://doi.org/10.1021/ja0734086) | 环加成本征反应性分析 |
| 14 | Stuyver & Coley, *Scientific Data*, 2023. [[3+2] Reaction Profiles](https://doi.org/10.1038/s41597-023-01977-8) | 大规模环加成外部基准 |
| 15 | [ORCA 6.1 Manual](https://www.faccts.de/docs/orca/6.1/manual/contents/structurereactivity/optimizations_TS.html) | OptTS、Hybrid Hessian 与 Hessian 复用 |

**引用口径 [裁决]：** 本表沿用方案输入给出的文献；其中序号 1–4、6–8、10–13 的方法学结论为原文结论，RPH 不重复声称；序号 5、9、14 为大规规模数据集/协议，只能作为外部参照，不能直接当作 RPH 标签来源。

---

## 14. 现状核验（对照 `origin/main` 与 GSM 实验分支）

### 14.1 核验方法

- 基线 1：`origin/main` @ `e9a77ea`（L4 AvgFlow 双任务、product-first PEB + TS 鞍点门控已合并）
- 基线 2：`origin/feat/v5-reverse-gsm-pilot` @ `aa18aa4`：在 `f7be058` 之上新增 `scripts/v5/reverse_gsm_pilot.py`（224 行），**不含** `main` 的 `b577110`（L4 AvgFlow）与 `e9a77ea`（product-first PEB + 鞍点门控）
- 方法：逐文件阅读 `rph_core/v5/planning/`、`config/defaults.yaml` 的 `v5:` 段、`rph_features/specs.py`、`rph_core/utils/qc_interface.py` 与 CI 配置；不运行真实量化。
- 结论：方案对"当前流程"的判断总体成立，但 **§14.3 的七处必须修正**，其中两处会直接导致实现返工或 CI 失败。

### 14.2 状态表

| # | 项目 | 方案原文状态 | 核验结论 | 证据 |
|---|---|---|---|---|
| 1 | GFN-FF 构象搜索 | 已完成初步本地 Benchmark | **仓库外**：代码库内无任何 GFN-FF/`gff` 支持，本地 Benchmark 资产未提交 | `rph_core/utils/qc_interface.py:1535,1554`（仅 `gfn_override` 0/1/2） |
| 2 | GFN-FF 正式接入生产流程 | 尚未确认 | **确认未接入**；L4 现为 AvgFlow 64M 两任务，且 AGENTS.md 明文 *no CREST fallback* | `config/defaults.yaml:949`（`v5_L4_avgflow64m_gfn2_hf3c_v1`）、`rph_core/v5/planning/profiles.py:108` |
| 3 | 逆向 GSM 实验入口 | 已提交 | **分支级完成**：仅存在于 pilot 分支的 224 行脚本，未进入 `main` | `scripts/v5/reverse_gsm_pilot.py` @ `aa18aa4` |
| 4 | GSM 正式 Planner/Executor 接入 | 未完成 | **确认未完成**：job 类型与 planner 无 GSM；`path_scan` 仅为预留类型 | `rph_core/v5/contracts.py`（`JOB_TYPES`）、`rph_core/v5/planning/profiles.py:128,139`（仍为 `peb_scan`） |
| 5 | GSM 真实量化 Benchmark | 未完成 | **确认未完成** | 同上 |
| 6 | TS 频率复用 | 已部分实现 | **比方案描述更完整**：独立 `frequency` obligation 已在同几何条件下复用 `ts_opt` 谱，并写入 `reused_from`/`reuse_reason` | `executor.py:1129-1170` |
| 7 | IRC Hessian 复用 | 已部分实现 | **TS→IRC 已实现**：复制 TS `.hess` 为 `init.hess` 并 `InitHess read`，缺失时回退 `calc_anfreq` | `executor.py:1988-2011` |
| 8 | L3→L2 直接继承 | 需要进一步修改 | **确认未实现**：L2 仍有 `edge_jobs=("peb_scan",)`；`_run_ts_opt` 以本层扫描 seed 为主、prior TS 为 fallback | `profiles.py:139`、`executor.py:862-919` |
| 9 | F1–F4 扩展 | 待实现 | **部分已有**：`f1.2.0` 已含 F1×5、F2×10、F3×9、F4×2；新增项见 §6 各表"现状"列 | `rph_features/specs.py:30,138-188` |
| 10 | 多保真自动调度 | 待实现 | **确认未实现**：仅 `batch.levels=[L4,L3,L2]`，无覆盖率/分流逻辑 | `config/defaults.yaml`（`v5.batch`） |
| 11 | 跨级/跨反应资产复用 | （方案 §7.1） | **确认未实现**：`cache_key` 含 `level` 与 `profile_id` | `obligations.py:318-327` |
| 12 | 按任务分配 CPU | （方案 §7.4） | **确认未实现**：`total_cores=20`、`cores_per_worker=20`、`max_workers=1` | `config/defaults.yaml:847-851` |
| 13 | 核时统计 | （方案 §7.5） | **部分**：真实资产已记 `wall_time_s`，但无 `cpu_core_hours`，dry-run 资产无耗时字段 | `executor.py:87,785,2492` |

### 14.3 必须修正的七处假设 [裁决]

**（1）L4 的现状不是 CREST/GFN2，而是 AvgFlow 双任务；本方案是一次策略反转。**
`AGENTS.md` 明确写了 "There is no CREST fallback"，`profiles.py` 的 L4 是 `conformer_generate` + `conformer_search`。因此 §2.6 的裁决必须由两人在 Wave 0 明确签字；在此之前，不得删除 AvgFlow 相关代码与测试。

**（2）`v5.path_search` 这个键名会让 CI 直接失败。**
`tests/test_v4_no_legacy_runtime.py:33` 的 `FORBIDDEN_CONFIG_KEYS` 含 `"path_search"`，而 `_config_keys()`（47–52 行）**递归收集整份 `defaults.yaml` 的所有键**，不区分 V4/V5 子树。建议：

- 键名改为 `v5.pathway`（或 `v5.route_search`）；
- 同时把该测试的扫描范围限定到 V4 子树，否则任何 V5 同名键都会误判。

**（3）TS 验证并不是"只有虚频计数"这么粗糙，缺的是方向投影与端点拓扑。**
`main` 已有 soft-saddle 阈值（`executor.py:985`、`soft_saddle: |imag| < soft_cm1`）与"TS 能量必须高于反应物"的门控（`executor.py:1035` 附近）。V5.1 要补的是：`s_mode` 投影、目标成断键方向判定、端点拓扑恢复。**不要把已有门控重写一遍。**

**（4）"L2 再次 PEB"成立，但 PEB 已不是旧的 substrate-first。**
`main` 默认 `scan_direction=product_first`（`scan_direction.py`），并新增了"峰必须在窗口内部、能垒 ≥ 1 kcal/mol"的剖面校验。因此 Benchmark P01"旧版逆向 PEB"需要**显式实现历史方向或显式标注**，否则 P00 与 P01 会退化成同一条协议，失去"区分搜索方向贡献"的意义。

**（5）分级 OptTS 预算的收益点是真实的，但落点要改。**
`executor.py:972-977` 把 `max(int(options_max_cycles), 200)` 写死，并强制 `initial_hessian="calculate"`；`L3` 配置里写 `max_cycles: 100` 也会被抬到 200。改动应落在 `_execute_ts_opt` 的 floor 与 Hessian 策略，而不是只改 YAML。

**（6）F1–F4 是"扩展"而非"新建"。**
P0-8 的实际工作量集中在：偶极矩、局部配位数、双向 FMO/硬度/亲电指数、Wiberg/Mayer 分离、F2 的预组织加权量、F3 的路径曲线量、F4 的预组织/异步性差值。

**（7）`ts_seed_policy` 目前是"记录但不生效"的死配置。**
PEB 扫描的 TS 种子恒取能量峰（`executor.py:1599` `ts_seed_module.energy_peak_frame`）；knee-shift 选择器 `select_ts_seed`（`ts_seed.py:128`）只被 `tests/test_v5_ts_seed.py` 调用。`v5.planning.select.ts_seed_policy` 会被读取并写入证据（`executor.py:1703-1709`），但**不改变行为**；`CHANGELOG.md` 中"peb_scan now runs V4's knee-shift selector"的描述与当前代码不符。

V5.1 的 GSM 初猜与 P0-3/P0-5 都依赖种子质量，因此 Wave 0 必须二选一：把选择器接通（推荐），或在资产与文档中明确"当前恒为 `energy_peak`"，避免队友按配置以为已启用 knee-shift。

### 14.4 风险登记

| 编号 | 风险 | 影响 | 缓解 |
|---|---|---|---|
| R1 | AvgFlow↔CREST 策略反转未达成共识 | L4 返工 | Wave 0 签字；保留双引擎开关 |
| R2 | `v5.path_search` 键名触碰 V4 禁用键测试 | CI 失败 | 改名 + 收窄测试范围（§14.3-2） |
| R3 | pyGSM xTB 后端不传多重度 | 开壳层不可用 | 第一代冻结闭壳层；开壳层走 PEB/DFT（§3.8） |
| R4 | `max_gsm_iters` 不是硬梯度上限 | 成本失控 | 增加 `max_gradient_calls` 与超时 |
| R5 | 成本数字与加速比未实测 | 规划失真 | 全部标 `[预算]`；Wave 3 回填实测 |
| R6 | L2 选择性覆盖改变训练分布 | 模型偏置 | `theory_level` 显式列；覆盖率报告 |
| R7 | 几何哈希不一致导致错误复用 | 科学错误 | `calculation_identity` 校验 + 复用审计 |
| R8 | 外部数据集标签口径（自由能 vs 电子能） | 错误结论 | 只做排序/几何对照（§9.5） |

### 14.5 需要同步修改的既有文档

| 文档 | 需要修改的内容 | 触发时机 |
|---|---|---|
| `AGENTS.md` | L4 段落（AvgFlow 双任务、"no CREST fallback"）；V5 测试清单 | Wave 0 裁决后 |
| [`V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](V5_STAGE1_IMPLEMENTATION_CONTRACT.md) | 新增 `reaction_path_asset.v1` 字段与状态机；配置键说明 | P0-3 前 |
| [`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md) | 标注"默认引擎由 V5.1 接管，AvgFlow 为可选后端" | Wave 0 |
| `README.md` / `README.zh-CN.md` | 已在本次提交加入本方案索引行 | 已完成 |
| `CHANGELOG.md` | 已在本次提交加入 Unreleased 条目 | 已完成 |


---

## 15. 最终研究定位

本轮 RPH-C 应正式收敛到三个核心计算算子：

| 算子 | 引擎 | 职责 |
|---|---|---|
| **构象空间搜索** | CREST/GFN-FF | 以低成本获得足够充分的构象系综 |
| **反应空间搜索** | Reverse SE-GSM/GFN2 | 从产物优势构象出发生长路径，获得高质量 TS 与中间体候选 |
| **驻点验证与电子结构精修** | Multi-fidelity QC | 通过有限的高级别计算获得充分、可靠的物理描述符 |

整个 RPH 的研究逻辑保持不变：

```text
RPH-P : 化学反应空间的定义
RPH-C : 本征物理信息的计算
RPH-F : 物理化学信息的结构化
RPH-M/T: 宏观规律与残差学习
```

> **我们没有必要精确求解每一个微观化学问题，真正需要的是以尽可能低的计算成本，获得足以支撑宏观化学预测的本征物理信息。**

因此，RPH-C V5.1 的成功标准，不是拥有更多高级别量化功能，而是**使用更少的计算资源，获得更多可解释、可比较、可复用的化学信息**。

短期内应优先完成 **GFN-FF、逆向 SE-GSM、跨级别计算复用** 三项工作，让 RPH 尽快进入大规模真实数据生产阶段。PES2TS 与 AvgFlow 等自研算法继续作为独立研究任务，成熟之后替换对应底层算子，而不再阻塞整个 Phorbol 研究的推进。

---

## 16. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-12-08 | 将 RPH-C V5.1「整体提速与计算流程重构」草案冻结为本仓库的 RPH-C 开发方案；对照 `origin/main` @ `e9a77ea` 与 GSM 实验分支 `aa18aa4` 核验现状（§14）；冻结理论级别矩阵（§5.1）、GSM 配置（§3.3）、路径资产契约（§8.4）与 P0/P1/P2 边界（§12） |

---

## 附录 A　术语与索引约定

| 术语 | 含义 |
|---|---|
| AtomUID / AtomMap | RPH-P 反应图内的稳定原子标识（映射号） |
| XYZ 索引 | 几何文件中的 0-based 或 1-based 原子序号；`qc_asset.v1` 与 XYZ 文件使用 0-based，pyGSM 驱动坐标使用 **1-based**，转换必须在 planner 记录 |
| formation / breaking bond | 反应图 `bond_edits` 中的 `form` / `break`；`change_order` 不是几何成断键 |
| DLC | Delocalized Internal Coordinates，GSM 的路径坐标系 |
| CI | Climbing Image，只对最高能节点做鞍点精修 |
| mRRHO | 修正的刚性转子谐振子热化学模型 |
| WBO | Wiberg 键级；与 Mayer 键级不是同一物理量 |
| `C_valid_TS` | 每个正确验证 TS 的平均 CPU 核时（含失败） |
| `s_mode` | 虚频振动向量与反应中心向量的投影余弦 |
| PEB | Product-Edge Breaking / 限制性扫描路径搜索（现有回退引擎） |
| P_preorg / G_preorg | 电子能加权预组织比例 / 代理自由能（非严格热力学量） |

## 附录 B　Wave 0 待决清单

| # | 待决项 | 建议默认 | 影响 |
|---|---|---|---|
| D1 | L4 是否保留 `conformer_generate` 作为默认第一段 | 默认关闭（CREST/GFN-FF） | L4 引擎与 GPU 资源 |
| D2 | `max_gradient_calls` 是否作为硬预算 | 4000 | GSM 超时与失败率 |
| D3 | 第一轮 OptTS 预算 50 步 | 50 → 100 → 200 | TS 成功率 vs 成本 |
| D4 | `s_mode` 阈值 | 0.3 | 错误 TS 拦截率 |
| D5 | 构象最终窗口 8 或 10 kcal/mol | 8.0 | 系综覆盖率 |
| D6 | L1 是否进入批处理默认列表 | 否（锚点单独跑） | 成本 |
| D7 | 路径资产是否独立 schema 文件 | 是（`reaction_path_asset.v1`） | 契约与测试 |
| D8 | 外部 benchmark 仅做排序相关性验证 | 是 | 论文口径 |
| D9 | L2 混级特征是否新增 `theory_level` 列 | 是 | 训练一致性 |
| D10 | 自适应构象终止是否进 P0 | 否（P1） | 首轮进度 |
