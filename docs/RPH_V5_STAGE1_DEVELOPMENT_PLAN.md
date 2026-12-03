# ReactionProfileHunter V5 第一阶段开发大纲
## 硝酮 [3+2] 全表机理计算与训练

**版本基线**　2026-11-30；本地 ReactionProfileHunter 提交 `3abbaecdd0b3c8cad6c4106c6e3ea07b6071e437`。本文是四个开发 Agent 的任务书。现有函数与建议新增接口分别标明。V5 的目标包含计算与训练，本次实际执行了数据审计、代码核查和选定的 V4 回归测试。

### 1　第一阶段交付什么

将附件 V5.0 的“全表前体描述符”作为第一个可运行里程碑，把原 V5.1 的**本表 [3+2] 标准机理、竞争路径、训练和逐行回查**提前纳入同一期发布。四类环加成共用图结构，首期优先验收硝酮。建议采用以下精度覆盖，此为排程选择。

| 交付 | 本期覆盖 | 科学完成条件 |
|---|---|---|
| L4 前体与构象 | 每个已确定的活性反应物；按物种身份去重，保存与原始前体的对应 | 可读取的构象、相对电子能、排序依据、几何和电子性质覆盖；每个来源行能找到资产或具体缺口 |
| L2 标准机理 | 全表每条已核准的主路径、明确的竞争产物路径，以及已指定的替代机理/副反应；每条必要基元边分别计算 | 反应物参考、必要中间体、目标 TS、产物、双向 IRC 或经预先定义的同等端点证据齐备。仅有候选 TS 或缺边的路径保持未完成 |
| L3／L1 配对验证 | L3 先与 L2 共同覆盖代表性分子内、分子间及竞争体系；L1 锚点在看训练结果前按反应类型和可用资源登记 | 交付每个协议的实际样本与耗时、桥接能量和配对误差；若科研问题需要全表四级，以同一任务清单扩展 |
| T 训练 | 所有原始行进入标签台账；产率、选择性与精度消融各有独立运行结果和分母 | 交付逐观测折外预测、条件残差、折分组、模型与指标，或任务在当前数据上的明确不可估计原因 |

“全表完成”由两张清单对账。**来源覆盖**计算已登记原始行数／原始行总数；**机理完成**计算证据齐全路径数／全表拟研究路径数，同时列出仍待化学指认的来源行及未定路径数。未定项会阻止宣布全表机理完成。训练另报实际使用的观测数、底物数、文献数及覆盖率。这样可以先发布真实的中期训练结果，同时继续补最慢的路径。

### 2　当前表的任务底数

附件计划已通读。上传工作簿的记录大小为 14,966 字节，当前会话未能取得上传件字节作哈希比对。下列逐格统计取自项目本地同大小文件 `[3+2]数据收集(1).xlsx`，SHA-256 为 `ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf`。正式导入时在指定文件上执行文末核数程序，并保存实际源文件哈希。

| 审计项 | 当前工作副本的结果 | 对开发的影响 |
|---|---:|---|
| Sheet1 数据区 | 第 3–52 行，50 条产物或反应记录，11 列 | 只展开 Excel 声明的合并区域；第 52 行不能顺延继承 #47 |
| 实验、来源 | 47 个编号，另 1 条无编号记录，15 个非空 DOI 去重值 | #2、#31 各对应两个产物行；无编号行单列，来源待补 |
| 结构 | 17 组底物 SMILES 字符串，点号拆分后 19 个去重原始底物组分；19 组原始底物–产物结构对 | 活性硝酮、产物立体分支、中间体和构象都会改变任务量。19 个组分不能直接填为 19 个 TS 或 19 条已确认路径 |
| 产率 | 41 个普通数值、1 个两步总产率、1 个上界、3 个 n.r.、1 个 n.d.、3 个空值 | 41 个为待核口径的点标签上限，覆盖 13 组原始底物、12 个 DOI；需核实单品/混合及分离/NMR 后再给训练样本数 |
| dr | #25–28；1:1、>20:1、>20:1、12:88 | 同一原始底物组合、同一 DOI，表中只有同一份产物结构表示。先确认 A/B 的两个结构与顺序 |
| 分子式预检 | 19 组原始结构对均可由本机 RDKit 读取，8 对两端分子式不同 | 只作分流。分子式一致仍须验证原子映射、反应中心与立体信息 |

**逐组排工**（编号为表内实验编号；最后一项使用 Excel 行号）。

| 来源 | P/C 的首个任务 | T 如何使用 |
|---|---|---|
| #1、#3、#29、#35、#47 | 核对直接环加成的中心与立体构型；优先取 #3 跑分子内端到端试算 | #1 的 54% 为两步收率，独立记载。其余依照各自行的测量口径 |
| #2 | 一次实验两条产物记录，两对原始端点均相差 H₂；确认活性物种、氧化和分支关系，再指定各边 | 41%、28% 分别绑定产物；默认不生成 dr |
| #4–9 | 同一组原始结构，原始 R/P 相差含硅片段。补全脱保护／活性物种与环加成的边界 | 6 次条件观测，#8 为 <10%；同组切分 |
| #10–23 | 优先验证同一活性图。若确有不同活性物种，单列有结构依据的新图 | 14 次条件观测；包括 n.r. 和微波条件，可验收计算去重与条件残差 |
| #24–28 | 两种反应物分别建档。采用一致的分离反应物参考，补核两种立体产物与分支各自的映射 | #24 为 n.r.；#25–28 为 2 个点比例、2 个单侧界。先用作同体系选择性检验 |
| #30 | 原始两端相差 H₂；判明为串联转化、录入差异或另外一步 | 原始 56% 保留，待确定对应哪一级产率 |
| #31 | 两个明确给出的产物结构，优先检查区域连接和立体化学，共用核准前体；两条边都需覆盖 | 39%、51% 各属一个产物；核实共同收率基准之后才可计算表观分配 |
| #32–34 | #32 为双组分且无产率，仍做机理；#33、#34 底物–产物涉及引入氮等组成变化，先定义原位活性硝酮 | #32、#34 保存缺失标签，#33 的 79% 核对是否一锅总产率 |
| #36–45 | 同一原始底物的 10 条条件记录，原始两端相差 O₂；核实还原生成活性物种的范围，确认哪些共享环加成边 | 逐项保留试剂与时间；#39 为 n.d.，#40 为 n.r. |
| #46 | 氧化条件且原始端点组成变化；核准活性硝酮与环加成的对应 | 61% 的观测落在实验层，核对串联产率口径 |
| 第 52 行 | 不同底物、产物、浓度、温度和时间；建立临时来源 ID，优先独立审图 | 原表无编号、DOI、产率。可算结构，保留待补来源与标签 |

原位反应有两个需分开回答的问题。研究环加成本征性时，必须重建活性硝酮到环加成产物的边。若要解释整条串联路线或某个副产物，另在图中登记并计算生成、氧化、重排等所需基元边。每个实验都记录 `mechanism_scope` 和 `yield_scope`。原始缺氮、脱保护或氧化还原的两端不能直接提交成同一条守恒 [3+2] 边。

### 3　四个 Agent 的共同接口

四份资产独立版本化。只在 T 的连接表保存 `source_row_id / experiment_id / observation_id → reaction_id / pathway_id / product_id`。工作簿读取器由 T 所有，导入时按列投影结构候选交给 P；P 可以接收人工核定的活性物种、端点、证据指针和化学角色。实验温度、溶剂、试剂用量、反应时间、产率、dr 与整行原文仅由 T 保存。参与成键的分子以化学物种身份进入 P。

| 所有者／拟新增交换文件 | 主键与必需字段 | 消费者 |
|---|---|---|
| P · `reaction_graph.v1.json` | `reaction_id, revision, species[], pathways[], steps[]`；物种包括保留立体的结构标识、电荷、多重度；步骤包括计量、起止物种、映射、键编辑；路径含有序步骤、候选角色、化学审核状态 | C 消费指定物种／边和 TheoryProfile；F 使用中心定义与路径顺序 |
| C · `qc_asset.v1.json` | `asset_id, species_id/step_id, conformer_id, profile_id, job_type, geometry_sha256, engine_version, units, files[], evidence, status`；文件项含相对路径与哈希，能量注明方法／参考 | F 按资产及证据提取；C 自有 SQLite 负责队列、租约、重试 |
| F · `species_features / path_features / pair_features.parquet` | `entity_id, feature_version, profile_id, feature_id, value, unit, status, source_asset_ids`；路径对有有序 A/B、共同参考和方向 | T 构造按等级／特征族的训练视图。禁止把会泄漏实验结果的命名或来源 ID 当特征 |
| T · `observations / fold_assignments / oof_predictions.parquet` | `observation_id, experiment_id, source_row_id, product_id/pool_id, condition_id, value_kind, lower, upper, units, yield_scope, group_id`；另有来源位置、原始值、测量方法、是否已指派与纳入理由 | 训练、评价和全表回查 |

**缓存粒度。** 原始文件/行的哈希仅用于导入审计。单物种键由标准化立体结构、电荷和自旋确定；构象作业键再加入初始几何或构象生成策略、随机种子、理论协议、程序版本及必要数值选项。基元边作业键纳入该边的端点、反应中心、电子态、输入几何及方法。保留整图 revision 作溯源，孤立新增副边时已有物种和其他边应命中缓存。重复提交由 SQLite 唯一键和单写者租约保证幂等。缓存命中还需验证原始输出及所需波函数的哈希和完成标志。

### 4　Agent P · 化学定义与 S0

**现有代码。** `rph_core/steps/mechanism_classifier/s0_record.py::load_s0_reaction_record` 读取 trusted CSV，要求 mapped reaction、受信判定及恰好两对成键；其签名包含整行。 `s0_artifact_writer.py::write_s0_artifacts` 已写 registry、branch plan 和 mapping；`_build_mechanism_graph` 只构造主边，`_source_data` 还会带入整行。`dr_completion.py::_select_flip_targets` 有呋喃相关先验。`config/mechanism_templates.yaml` 已有四类模板，[3+2] 当前默认一步协同。

**开发顺序。**

1. 新增 `compile_graph(structure_candidates, approved_edits, template) -> ReactionGraph`。维护“原始前体 → 活性物种 → 基元步骤 → 产物”的角色关系和原文定位；将本表所有不守恒结构对排入核对清单。保留原始 SMILES，对用于身份比较的结构另存规范形。
2. 把立体、区域、替代机理、化学副反应区分为路径类型。优先使用显式产物结构，Dr 数值、major/minor 或自动翻面均不得用来确认分支身份。未指派的竞争端点留待核定；允许为同一产物定义多条不同机理。
3. 检查分子式、总电荷、电子态、原子映射唯一性、成键前后和键级变化。任意边接受可变数量的键编辑；经典协同环加成的两条新 σ 键留作该模板的局部规则。原子映射号、SMILES 下标和 XYZ 下标独立保存；在生成 PEB 输入前调用 `rph_core/utils/atom_mapping.py::resolve_peb_forming_bonds`。
4. 给 C 分批交付已核定边，给 T 回传输入记录到稳定化学 ID 的连接。发现不同中间体时提出新 revision，保留旧图与旧计算证据。

**验收。** #3 能编译一条有明确端点的边；#31 保留两条不同产物分支；#24–28 保留两个反应物；#33/#34 原始底物到产物的净变化通过活性物种分层处理；缺少副产物时不能把主产物复制过去。改变条件/标签后，P 输出的化学内容哈希不变。

### 5　Agent C · S1–S4 与真实计算

**现有代码。** 复用 `rph_core/v4_orchestrator.py` 的变体遍历、`steps/conformer_search/censo_lite_runtime.py`、`steps/step2_retro/peb_scanner.py`、`steps/refinement/engine.py::RefinementEngine`、`steps/fidelity_profile.py::FidelityProfile`、`utils/qc_jobs.py` 及 `utils/v4_checkpoint.py::V4Checkpoint`（后六项相对 `rph_core/`）。V4 已有按变体的计算和恢复。当前仍有单一 precursor、每个变体一个 TS 加可选 INT、缺支路结构时回退主产物等假定。既有 S3/S4 方法与附件不同，需要独立 V5 profile 和兼容入口。

| 协议 | 实现目标（以附件为准） | 交付证据 |
|---|---|---|
| L4 | CREST/GFN2-xTB 对独立活性物种作构象搜索；r²SCAN-3c SP，B97-3c 保留为另一个带标识的选择 | 原构象、去重与失败统计、电子能排序、需要的电子性质输出。冻结保留构象规则，避免沿用含温度布居的截断 |
| L3 | PEB/PATH 按边给初猜；ORCA XTB2 OptTS + NumFreq，r²SCAN-3c EnGrad/SP；补齐同口径反应物和中间体参考 | 代理电子能垒及振型检查、端点验证状态。不能覆盖 L2 已验证记录 |
| L2 | r²SCAN-3c 对 R/INT/P 做 Opt/Freq、对 TS 做 OptTS/Freq；双向 IRC 加端点检查；同几何保留 r²SCAN-3c 与 ωB97X-3c 能量 | 标准机理及桥接值、各驻点和边的原始文件、映射与证据；支持分步路径多个 TS |
| L1 | ωB97X-D4/def2-SVP 精修（预登记的小分子可选 def2-TZVP），revDSD-PBEP86-D4/2021 + def2-TZVPP/C SP | 独立锚点；记录开放壳层/多参考风险、实际方法与可比子集 |

**实现任务。** 新增 `plan_jobs(graph, profile) -> obligations` 和 `run_pending(obligations, resources) -> manifests`，先展开物种，再展开每条路径的每个基元步骤。分子间反应明确 `E_ref = Σ νᵢ E(Rᵢ)`，前络合物另外记；分步反应同时输出局部势垒和相对共同起点的驻点能量。模型默认气相。排查 `v4_orchestrator._condition_metadata`、`config/defaults.yaml`、CENSO 的 acetone 默认项、PEB 的 `--alpb`、ORCA 的溶剂块与 mRRHO 驱动的筛选。对渲染后的真实输入做快照断言。必要的算法内部参考温度只属于固定数值协议；实验温度相关热修正在 T。气相塌缩若使用统一隐式模型救援，另建 `profile_id`，保留气相失败证据。

**恢复与验收。** 复用 `attempt_recorder`、`stale_recovery`、`superseded_archive` 和结构级重试，一个分支失败后其他分支继续。资源调度同时限制总核数与可用物理内存（包括每核内存与实测额外开销）；先用代表体系实测峰值、CPU 时和每支路重试次数再估算全批。`_write_run_manifest` 改为逐个核销应有的 R/INT/TS/P 资产。极小值、TS 的目标虚频振型、IRC 正反端点身份分别验收；异常端点返回 P 复核；S4 失败保留 S3。删掉一份波函数应仅重算需要它的作业；相同任务中断重启后已完成的有效资产应复用。

### 6　Agent F · 独立本征特征

本地 RPH 的 `AGENTS.md` 将特征与训练放在外部 `RPH_Postprocess`。当前检出的代码包含生产资产的接口；外部训练/特征源码未在本项目中核实。建议先按独立包边界编写 `rph_features` 与 `rph_ml`，已有外部实现取得后可按相同契约接入。

| 特征族 | 首版提取 | 何时才可用 |
|---|---|---|
| F1 电子结构 | HOMO/LUMO、反应中心电荷与键级；固定原子身份、方法、单位和自旋通道 | `utils/charge_reader.py` 现支持 NBO/CM5/Mulliken；Hirshfeld 和 Mayer 要核对 C 的输出并补解析。xTB 电荷/Wiberg 使用不同字段 |
| F2 构象系综 | 相对电子能、中心距离/夹角分布、固定几何规则的命中比例 `n_hit/n_valid`，以及最低命中构象相对最低构象的能量 | 阈值和去重规则版本化。有有效构象但零命中时比例为 0，预组织能缺失。无有效构象时两者均缺失 |
| F3 路径 | 每条边的 ΔE‡、反应能、TS 成键距离/异步性、模式与端点证据；多步保留完整能量序列 | 以 `steps/refinement/manifest_io.py::read_refinement_manifest` 读取并校验 schema、几何哈希、理论等级及两端化学身份 |
| F4 竞争 | 固定结构顺序 A、B，`ΔX_AB = X_A − X_B`；电子势垒同向定义 | 仅在同参考、单位、方法与覆盖规则下相减；交换 A/B 后差值变号。缺副路径输出带原因的缺失值 |

新增 `extract_features(graph, asset_index, feature_specs)`，只读文件，对每个值保留来源资产、公式版本、单位与质量标志。`utils/ml_quality.py::compute_ml_usability` 当前忽略 `geometry_consistent`，legacy 标志只表明几何/单点可用。F 按具体属性决定是否可用，得到 TS 能量和获得可信路径采用相应证据要求。重提取已具备资产的描述符，QC 调用次数应为 0；缺少性质时只列出精确的补算资产。不将 T 实验温度下的布居、Gibbs 修正或测量值写入 F。

### 7　Agent T · 全表标签、产率、选择性与消融

**标签与粒度。** 导入保留原始单元格、合并锚点、单位、Excel 数字格式、测量口径、产物指派和来源引用。普通百分比数值 0.41 转换一次得到 41%；`<10%` 留作上界；`n.r.` 保留无反应报告，`n.d.` 保留原文待释义；空值进入覆盖台账。两步总产率、目标单品收率、混合物总收率分开。只有同一实验、同一分母和足够的产物覆盖才能做 `Y_i=Y_pool × S_i` 的相应解释；已报告产物的和可以单列为“所报告产物合计”。多条路径通向同一产物时先汇总其贡献，再比较产物比例，可并列保存未经动力学假设的路径级特征。

| 任务 | 首轮模型／评价 | 交付 |
|---|---|---|
| 产率基线 | B0 训练折均值；B1 条件 Ridge；B2 本征 Ridge；B3 本征 Ridge + 条件 Ridge 拟合残差。条件字段含温度/范围、回流、微波、时间、溶剂、浓度、活化方式与试剂。预处理仅训练折拟合 | 同一观测集和折的逐行 OOF、以百分点计的 MAE、底物宏平均 MAE、逐组残差；独立报告受限/两步标签。可增结构简单基线衡量量化特征增益 |
| 选择性 | 固定 A/B，点标签 `ln(A/B)`；下界 `>20:1` 保留为单侧约束，原文顺序反转时同步翻转不等号。1:1 给 0，12:88 保留负号。模型从 F4 读取同方向特征 | #25–28 先完成同体系的逐条件排序、点误差和界限符合情况；若采用过渡态理论，T 另算条件下的 ΔΔG‡ 并注明其假设，`ln(A/B) ≈ −(G‡A−G‡B)/(RT)`。仅有电子能时标注代理；产物方向未核实保持待指派。单独报告跨底物评估当前只有 1 组 |
| 精度与信息量 | F1、F1+F2、加 F3、完整分支时加 F4；L4/L3 检验加入路径信息的整体收益；L3/L2 bridge 共用 r²SCAN-3c SP；L2 bridge/L2 在同几何上换 SP；L2/L1 报协议整体差 | 所有对照在交集观测上固定相同折，同时报道原始覆盖、配对数量、计算成本。本表单一反应族只能做族内评估；独立组不足以分折的锚点交付配对化学误差 |

**防泄漏实现。** 按核准活性底物身份冻结外层折，双组分体系保留底物组合并按拟研究的外推问题处理共享核心骨架。重复条件、同一实验的全部产物和路径必须同折。以留文献/骨架作敏感性分析；若同一底物跨文献出现，合并关联组或显式排除重叠训练样本。所有消融使用相同折文件。同一底物 14 行的条件系列另报组内误差，这个数字与外推到新底物的误差各有含义。

```python
# 训练核心伪代码。f 和 g 各自含其训练折拟合的缺失处理、编码和缩放。
for train, test in outer_group_splits:
    # inner_splits 仅在 train 内按独立底物分组，使用相对 train 的行号
    f_oof = cross_val_predict(clone(f), X[train], y[train], cv=inner_splits(train))
    g_fold = clone(g).fit(C[train], y[train] - f_oof)
    f_fold = clone(f).fit(X[train], y[train])
    y_intrinsic[test] = f_fold.predict(X[test])
    y_combined[test] = y_intrinsic[test] + g_fold.predict(C[test])
```

优先冻结固定正则强度，需选参时完全在相应训练数据内部完成。条件残差可以反映相关性，分解的可解释性和预测增益以 B0–B3 同折比较。选定流程后再用全体合格观测训练交付模型，最终条件模型仍使用全数据上的分组折外本征残差。来源、实验编号、QC 成败和筛选决策不作为化学预测变量。

### 8　四线怎样同日起跑，怎样合并

| 集成点 | P | C | F | T | 共同退出条件 |
|---|---|---|---|---|---|
| M0 · 冻结交换样例 | 定义一例单路径、一例有序竞争对、一例待核原位物种 | 输出对应的最小 manifest，含失败分支 | 用样例资产生成成功值及缺失值 | 完成真实表格导入、标签分类与分组 | 四方用同一 IDs、单位、符号及 schema 版本；样例仅用于联调 |
| M1 · 首批真算 | 优先 #3、#10–23、#24–28、#31，并行审其余组 | 修复基线测试，检查工具链并实跑；先发 L4，随即提交首批 L2 | 用真实输出替换样例；先出 F1/F2，再交 F3/F4 | 先跑条件基线与标签台账，收到 F 后生成首轮本征 OOF | 一条分子内、一组条件复用和一对已核准竞争路径能从来源行追到真实输出 |
| M2 · 滚动全表 | 补齐原位物种、未编号行、多组分、多产物和必要副反应 | 按边持续回填 L2，独立重试失败作业；并行跑预登记 L3/L1 对照 | 按 manifest 增量更新，列缺资产和不可比路径对 | 更新产率、选择性和消融；保存冻结折和历史运行版本 | 所有来源行有处置；每一条未完成机理有剩余工作与责任人 |
| M3 · 交付 | 冻结核准图与来源覆盖 | 交付 obligation 明细、原始资产、耗时和验证证据 | 交付不同层级的特征、单位和可用掩码 | 交付逐行 OOF、最终模型、范围/不可估计任务与可复现命令 | 用空输出目录重建 T 结果；换一个实验条件测试 P/C/F 资产复用；按第 1 节分母签收 |

**并行写入边界。** P 拥有 S0 和模板，C 独占 orchestrator、QC 接口和配置，F 只改独立特征包，T 只改独立训练包与工作簿入口。新增跨模块字段时由生产方提交契约样例、消费方提交读取测试，先合并兼容读写，再切换批量运行。首批真算完毕后用“各类待算边数 × 实测每边成本 ÷ 实际并发”分别估算剩余资源，单列失败重试和高精度锚点。

**预定 CLI 契约（待开发）。** 依次提供 `rph-t import-workbook`、`rph-p compile`、`rph-c plan/run/resume`、`rph-f extract`、`rph-t fit/evaluate` 和 `rph-t coverage`。每个入口显式传入上一模块的版本化文件、协议和输出位置。现有 `python -m rph_core --csv trusted.csv --rx-id ID --output DIR --stop-after s4` 可用作 V4 对照入口，仅适用已满足旧格式的 CSV。

**本次回归基线。** 在工作区临时目录复跑以下五个测试文件，共 55 项通过、4 项失败。失败集中于测试使用 `object.__new__` 构造 orchestrator 时缺 `rerun_failed_s3` 或 `rescue_only`。由 C 补齐测试构造方式，验证正常入口及恢复模式，再开展真实 QC 冒烟。这些测试未执行真实 ORCA/CREST 全表作业。

```bash
python -m pytest -q tests/test_s0_record_restore.py tests/test_v4_atom_mapping_contract.py tests/test_atom_mapping_peb.py tests/test_v4_variant_orchestration.py tests/test_orca_irc.py
```

### 附　可直接核对指定工作簿的最小程序

以下程序只读输入，显式展开 Excel 已声明的合并区域；不依赖文件名判断版本。另存为 `audit_seed.py` 后执行 `python audit_seed.py "实际工作簿路径"`。需 Python、openpyxl。更换表头或工作表时应明确更新导入映射。

```python
import hashlib
import sys
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook

source = Path(sys.argv[1])
book = load_workbook(source, data_only=True)
sheet = book["Sheet1"]
header = [c.value for c in sheet[2]]
assert header[1:4] == ["反应编号", "底物结构SMILES", "产物SMILES"]
assert header[9:11] == ["产率", "dr"]
for region in list(sheet.merged_cells.ranges):
    value = sheet.cell(region.min_row, region.min_col).value
    sheet.unmerge_cells(str(region))
    for row in sheet.iter_rows(min_row=region.min_row, max_row=region.max_row,
                               min_col=region.min_col, max_col=region.max_col):
        for cell in row:
            cell.value = value

rows = [r for r in sheet.iter_rows(min_row=3, values_only=True) if any(v is not None for v in r)]
substrates = {r[2] for r in rows if r[2]}
pairs = {(r[2], r[3]) for r in rows if r[2] and r[3]}
labels = Counter("numeric" if isinstance(r[9], (float, int)) else str(r[9]) for r in rows)
print("sha256", hashlib.sha256(source.read_bytes()).hexdigest())
print("rows / numbered experiments / substrate strings / pairs", len(rows),
      len({r[1] for r in rows if r[1] is not None}), len(substrates), len(pairs))
print("unique substrate fragments", len({f for s in substrates for f in s.split(".")}))
print("yield cells", labels)
print("dr cells", [(r[1], r[10]) for r in rows if r[10] is not None])
book.close()
```

**代码定位。** [S0 受信记录](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/rph_core/steps/mechanism_classifier/s0_record.py) · [S0 图和变体生成](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/rph_core/steps/mechanism_classifier/s0_artifact_writer.py) · [V4 编排器](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/rph_core/v4_orchestrator.py) · [精修引擎](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/rph_core/steps/refinement/engine.py) · [属性可用性代码](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/rph_core/utils/ml_quality.py) · [外部后处理契约](https://github.com/PengYangchao0808/ReactionProfileHunter/blob/3abbaec/docs/V4_ML_CONTRACT.md)
