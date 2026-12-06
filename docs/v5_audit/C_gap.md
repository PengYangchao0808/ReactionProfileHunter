# Agent C · V5 §5 差距审计（S1–S4 与真实计算）

- 审计对象：`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md` §5（第 76–89 行）
- 代码基线：`3abbaec`（V4.0.1）＋ `8aca5cc`(docs only)；工作树 `/home/xieningke/RPH`
- 审计方式：只读静态阅读 + 一次只读回归（`python3.11 -m pytest`）。**未运行任何 ORCA/CREST/xTB 作业，未修改源码。**
- 未核实项统一标注 **未核实**（凡需真实 QC 输出或 ORCA 版本行为才能成立的结论）。

---

## 0　速览

| 项 | 结论 |
|---|---|
| 新增代码量 | **2,300–3,400 LOC**（乐观口径 ≈1,600–2,000；悲观口径 ≈3,500–4,500） |
| 修改点 | **39 处 / 12 个文件**（其中 27 处为语义改动，其余为配置/字段/测试适配） |
| 人力估算 | **乐观 26 人日 / 最可能 34–40 人日 / 悲观 66 人日**（悲观=每个工作包都取上界，实际单次落地通常落在 34–40） |
| 置信度 | **中**（代码事实高置信；协议可行性受限于「未核实 ORCA 6.1.1 对 NumFreq+GFN2-xTB、ωB97X-3c、revDSD-PBEP86-D4 的支持」） |
| L1–L4 判断 | L4 中等改写 · L3 中等改写 · L2 中等改写 · L1 中等改写（几何层纯配置 + SP 层中等改写）；**无「重写」档** |
| 文档对 V4 现状描述 | **16 项陈述中 13 项准确、2 项部分准确、1 项不准确**，另 1 项重要遗漏（见 §10） |

一句话结论：**V4 的“骨架”能复用（变体循环、三遍 DAG、每结构 attempt 目录、stage 级 checkpoint），但 V5 要的“资产级义务(obligation)”在代码里根本不存在——`plan_jobs`/`run_pending` 是纯新写件；引擎必须改动的是「一几何多 SP」「强制双向 IRC」「按边多 TS」「按物种基组覆盖」四件事。**

---

## 1　复用表（可原样调用，≤10 LOC 胶水）

| # | 文件:行号 | 名称 | 复用于 V5 | 备注 |
|---|---|---|---|---|
| R01 | `rph_core/utils/qc_jobs.py:247,328,380,488` | `run_optimization/run_single_point/run_frequency/run_irc` | `run_pending` 的唯一 QC 出口 | 签名 `(spec, input_xyz, output_dir, config, subprocess_callback)`，无状态，天然按 obligation 调用 |
| R02 | `rph_core/utils/qc_models.py:10-65` | `QCJobSpec` / `QCJobResult` | obligation→job 的载荷 | 单 method/task 结构，需扩展（见 M24） |
| R03 | `rph_core/utils/qc_models.py:92-108` | `IRCJobSpec(direction="both")` | L2 强制双向 IRC | `init_hessian` 支持 `read|calc_anfreq|calc_numfreq` |
| R04 | `rph_core/utils/qc_jobs.py:54-66` | `_frequency_route_extras` | L3 `NumFreq` | 已支持 `task="numfreq"→NumFreq` 关键字（`:58`） |
| R05 | `rph_core/utils/identity.py:17-78` | `classify_ts` | TS 虚频/振型验收 | 返回 `stationary_point_class`，`valid_target_ts` 已是硬门槛 |
| R06 | `rph_core/utils/identity.py:524-600` | `_check_mode_alignment` | 振型 vs 成键方向 | 已用形成键投影，阈值 0.30 可配 |
| R07 | `rph_core/utils/identity.py:490+` | `classify_minimum` | 极小值验收 | 直接复用 |
| R08 | `rph_core/utils/attempt_recorder.py:28-86` | `AttemptRecorder` | 每 obligation 一个不可变 attempt 目录 | 结构级粒度，与 obligation 1:1 兼容；counter 续号 |
| R09 | `rph_core/utils/stale_recovery.py:209-315` | `classify_structure_recovery` | 按结构/按义务恢复 | 已存在，但 orchestrator 只用了 stage 级（见 M08 备注） |
| R10 | `rph_core/utils/superseded_archive.py:14-87` | `archive_stale_stage_outputs` | 阶段重算前归档 | 目录级 + `preserve` 白名单；对单资产太粗 |
| R11 | `rph_core/utils/stage_scheduler.py:61-134` | `resolve_stage_schedule` | 资源准入（核数×worker≤nproc，mem×worker≤mem） | 已含**物理内存**校验，缺“实测额外开销” |
| R12 | `rph_core/steps/conformer_search/censo_lite.py:1169-1200` | `_limit_orca_jobs_by_memory` | 每作业开销+每核下限的内存收窄 | 正是文档要求的“每核内存与额外开销”模式 |
| R13 | `rph_core/utils/provenance.py:build_provenance` | manifest 溯源 | `qc_asset.v1.json` 上层链路 | 直接复用 |
| R14 | `rph_core/steps/conformer_search/torsion_signature.py`+`deduplicator.py` | 扭转构象去重 | L4 去重统计 | 不改 |
| R15 | `rph_core/steps/refinement/engine.py:1700-1751` | `_run_pass2_rescue`（救援矩阵） | L2/L3 失败隔离现成 | 矩阵 cell 在 `rescue_matrix.py` |
| R16 | `rph_core/utils/v4_checkpoint.py:237-301` | `check_reuse(stage, scope)` | 复用判定原语 | 粒度只到 stage/scope（见 M10） |

---

## 2　修改表（现有代码必须动）

行号均为当前工作树实测行号。「LOC」为预估改动量（含紧随的适配）。

| # | 文件:行号 | 现状 | V5 需改 | LOC |
|---|---|---|---|---|
| M01 | `rph_core/v4_orchestrator.py:1574-1600` | `_load_variants`：无 `variant_registry.json` 即退化为 `product_major`，且 `branch_product_smiles` 缺省回退 `product_smiles` | 改为从 `reaction_graph.v1` 取物种/边；保留旧入口做兼容 | 60–90 |
| M02 | `v4_orchestrator.py:281-286` | **单一 precursor**：`canonical_precursor_smiles or mapped_precursor_smiles`，只有一条 S1 分支 | 多物种展开（每个活性反应物一条 S1） | 40–70 |
| M03 | `v4_orchestrator.py:965-1065` | 结构列表按变体拼装：`{variant}`(P) + `{variant}_ts` + 可选 `{variant}_int` | 由 obligation 展开（每条边的每个基元步骤、多 TS） | 180–260 |
| M04 | `v4_orchestrator.py:993-996` | `submit_ts`/`submit_intermediate` 单槽位 | 每边可多 TS/多 INT | 30–50 |
| M05 | `v4_orchestrator.py:1910-1932` | `_condition_metadata`：`solvent/temp/lewis_acid` 取自 `raw_row`，**`charge=0`、`multiplicity=1` 硬编码**（`:1916-1917`） | 电子态由 graph 给；实验条件只做记录、不进计算身份 | 40–60 |
| M06 | `v4_orchestrator.py:238` | `"condition": condition_signature` 进 `s0_signature_payload` | 条件变更不应触发 QC 失效 | 10–20 |
| M07 | `v4_orchestrator.py:675,683` | S2 签名包含 `"s0": s0_signature` 与 `step2` 整块配置 | 条件污染 → 改溶剂即重跑昂贵 S2 扫描 | 20–40 |
| M08 | `v4_orchestrator.py:1964-2075` | `_write_run_manifest`：仅 stage 级 `{status, manifest}` + 计数（`s1_complete/s2_complete/failed`） | **逐资产核销** R/INT/TS/P（文档明确要求） | 200–260 |
| M09 | `v4_orchestrator.py:2040-2053` | S3/S4 只要 manifest 存在即写 `"status": "complete"`（不读结构状态） | 按 `summary`/结构状态降级标注 | 30–50 |
| M10 | `v4_orchestrator.py:1079-1086, 1203-1210` | S3/S4 签名只含**输入**几何哈希 + 配置块 | 需含产出资产哈希（否则删波函数无法被发现） | 50–80 |
| M11 | `v4_orchestrator.py:1068-1101` | `s3_dispatch.resolution == "unresolved"` 直接 `continue`（跳过整变体 S3） | 按边继续，单边失败不阻断 | 40–60 |
| M12 | `v4_orchestrator.py:1288-1309` | 仅 s3/s4 调 `recover_stage`；命中即 `invalidate_from(stage)`（整阶段失效） | 下沉到结构/义务级（`classify_structure_recovery` 已具备） | 40–60 |
| M13 | `rph_core/steps/conformer_search/censo_lite.py:1438-1443` | `_apply_final_selection`：`(score-min)≤final_window_kcal(2.5)` 且 `[:max_keep(10)]` **截断** | 冻结保留规则，改为“全量保留 + 显式规则”，禁温度布居截断 | 60–90 |
| M14 | `censo_lite.py:1503,1526-1536` | `selected_id = manifest_candidates[0]`（最低自由能）；`selection_basis="complete_s1_free_energy"` | 改为电子能排序为依据，自由能仅存档 | 40–60 |
| M15 | `censo_lite.py:860-868` | 成功路径 `score = E(B97-3c) + G_rrho(xTB)` → **排序分含温度项** | 分离 `score_electronic` 与 `score_free_energy` | 40–60 |
| M16 | `censo_lite.py:239-280` | B97-3c SP 步骤写死标签/方法（`method="B97-3c"`、`purpose="rank every ... with B97-3c"`） | L4 要 r²SCAN-3c 主排 + B97-3c 副排（**一几何两 SP**） | 50–80 |
| M17 | `censo_lite.py:1524` | manifest 硬编码 `"selected_geometry_level": "GFN2-xTB/ALPB"` | 随协议参数化 | 10 |
| M18 | `rph_core/steps/conformer_search/censo_lite_runtime.py:255-268` | `run_sp` 默认 `solvent="acetone"`（CPCM/Acetone） | L4 默认气相 | 15–25 |
| M19 | `censo_lite_runtime.py:300` | mRRHO 溶剂三级 fallback 全部落到 `"acetone"` | 显式配置，禁隐式 | 15–25 |
| M20 | `censo_lite.py:251` | CREST `f"ALPB({crest_cfg.get('solvent','acetone')})"` | 同上 | 10 |
| M21 | `rph_core/steps/step2_retro/peb_engine.py:2321-2470` | 现役 S2 终点：ORCA GFN2 松弛扫描 + B97-3c 帧 SP → 拐点选 TS/INT **种子**；**无 OptTS、无 Freq** | L3 需 XTB2 OptTS + NumFreq + r²SCAN-3c EnGrad/SP | 120–180 |
| M22 | `peb_engine.py:1287,1313,1371,1758` | 字面 `--alpb acetone`（legacy xTB 路径） | 显式化/删除隐式默认 | 20–30 |
| M23 | `peb_engine.py:1758` | `config["theory"]["optimization"]["solvent"]` —— **该键在 V4 已不存在**（`tests/test_v4_protocol_contract.py:25` 断言 `"optimization" not in theory`），故恒为 `acetone` | 死默认值，须删 | 5 |
| M24 | `rph_core/steps/refinement/engine.py:1143-1156` | `_build_single_point_spec` 单一 SP spec | 一几何多 SP（r²SCAN-3c + ωB97X-3c） | 40–60 |
| M25 | `engine.py:2860-2890` | pass3 只跑一个 `sp_outcome` | 循环多 SP + 各自归档 | 50–80 |
| M26 | `engine.py:3573-3577`（`_build_structure_payload`） | 单槽位 `sp_status/sp_energy_hartree/sp_output` | 加 `sp_results[]` 列表（含 method/basis/energy/hash） | 40–70 |
| M27 | `engine.py:2426-2496` + `:1908-1915` | IRC 只在 INT 塌缩救援 `R4 irc_midpoint_recovery` 里跑 | L2 要求**每个 TS 双向 IRC + 端点身份**为常规定步 | 120–180 |
| M28 | `engine.py:3618-3616`（payload）、`models.py:126-127` | `irc_status/irc_endpoints` 字段存在但正常路径恒 `not_run` | 打通并写入验收结论 | 40–60 |
| M29 | `rph_core/steps/fidelity_profile.py:93-143` | `_STAGE_DEFAULTS` 只有 `S3/S4` 两档；字段为**标量单值** | L1–L4 四档 + 协议级（而非阶段级）profile | 120–180 |
| M30 | `fidelity_profile.py:258-262` | `_normalize_stage` 非 S3/S4 直接 `raise` | 需接受 `L1..L4` 或 `profile_id` | 20–30 |
| M31 | `fidelity_profile.py:472-482` | `_coerce_str(solvent, default="acetone")`：**空串会回落 acetone**，无法表达气相 | 支持 `none/gas` 显式语义 | 30–50 |
| M32 | `fidelity_profile.py:296-298, 550-555` | `sp_method/sp_basis/sp_aux_basis` 单值 | → `single_points: tuple[spec,...]` | 40–60 |
| M33 | `fidelity_profile.py:353-356` | `from_config(config, stage)` | → `from_config(config, profile_id)` 兼容旧签名 | 30–50 |
| M34 | `rph_core/steps/refinement/manifest_io.py:25-49`, `models.py:59-134` | manifest v1 单 `sp_*` 字段；`StructureRequest` 无 per-request theory 覆盖 | 加 `sp_results`、`theory_override` | 60–90 |
| M35 | `config/defaults.yaml:65-175 / 176-425` | 双写：legacy `theory.s3_low_level|s4_high_precision` + `refinement.s3|s4`；`single_point` 是**单个 dict** | 新增 4 档协议块 + `single_points` 列表 | 150–220 |
| M36 | `config/defaults.yaml:73,124,138,166,373-375,416-417,438,447,644,690` | **10 处 `solvent: acetone`** | 气相默认 + 协议显式 | 计入 M35 |
| M37 | `rph_core/utils/method_registry.py:274-284` | 未注册方法**静默回落** `hybrid_gga + RIJCOSX + def2/J + def2-TZVPP` | ωB97X-3c（3c 自含）、RI-revDSD-PBEP86-D4/2021（双杂化，需 RI-MP2 aux C）会渲染成错误输入 | 40–60 |
| M38 | `rph_core/utils/qc_jobs.py:328-378` | `run_single_point` 只回收 `energy_hartree`，**无 EnGrad 解析** | L3 的 r²SCAN-3c EnGrad | 60–100 |
| M39 | `rph_core/steps/step3_lowlevel/__init__.py:25`（及 `step4_highlevel`） | 缺 `from __future__ import annotations` → 在 Python 3.9 导入即 `TypeError: unsupported operand type(s) for \|` | 环境兼容（本机 `python` = 3.9.25，`python3.11` 才可跑测试） | 2 |

**修改点小计 39 处 / 12 文件（`step4_highlevel/__init__.py` 需与 M39 同改）；语义性改动（M01–M14, M21, M24–M33, M37–M38）共 27 处。**

---

## 3　新增表（代码里不存在，须新写）

| # | 拟新增 | 内容 | LOC |
|---|---|---|---|
| N01 | `rph_core/steps/planning/obligations.py` | `Obligation` 数据模型（id/species_id/step_id/role/kind/profile_id/theory/input geometry 来源/depends_on/expected evidence）、稳定 job-key（含几何哈希+方法+版本） | 260–340 |
| N02 | `.../planning/plan_jobs.py` | `plan_jobs(graph, profile) -> obligations`：物种展开 → 路径/基元步骤展开；`E_ref = ΣνᵢE(Rᵢ)`、前络合物单列、分步路径“局部势垒 + 共同起点”双输出 | 420–560 |
| N03 | `.../planning/run_pending.py` | `run_pending(obligations, resources) -> manifests`：义务→`qc_jobs` 派发、核数+物理内存准入、重试、幂等、失败隔离 | 480–650 |
| N04 | `.../planning/asset_store.py` | `qc_asset.v1.json` 写入（`asset_id/geometry_sha256/engine_version/units/files[]/evidence/status`）+ **产出文件哈希台账 + 依赖闭包**（删波函数只重算依赖） | 300–420 |
| N05 | `.../planning/protocols_l1_l4.py` | L1–L4 预设注册与解析；按物种的基组覆盖（L1 “小分子可选 def2-TZVP”） | 250–350 |
| N06 | `.../planning/cli.py` | `rph-c plan/run/resume` | 140–200 |
| N07 | `rph_core/utils/qc_asset_models.py` | 资产/证据 dataclass（若并入 N04 则减半） | 80–120 |
| N08 | engine 内新增：多 SP 循环、EnGrad 回收、IRC 验收流 | 见 M24/M27/M38 的“新增侧” | 120–180 |
| N09 | `rph_core/utils/method_registry.py` 新增条目：`WB97X-3C`、`REVDSD-PBEP86-D4`、`XTB2` | 3c 自含标记 / 双杂化 RI 配置 / 半经验 XTB2 | 40–60 |
| N10 | 验收与快照断言（`tests/test_v5_*.py`） | 极小值、TS 振型、IRC 双向端点、S4 失败保 S3、删波函数重算、渲染后 ORCA 输入快照 | 380–560 |
| | **合计** | | **2,470–3,440 → 报 2,300–3,400** |

> 说明：若 `plan_jobs/run_pending` 只做“薄壳 + 逐结构复用 `RefinementEngine.run()`”，新增可压到 **1,600–2,000 LOC**；若按 §3 缓存粒度落 SQLite 唯一键/单写者租约 + 全资产依赖闭包，则到 **3,500–4,500 LOC**。

---

## 4　L1–L4 协议 × 现状矩阵

### L4　前体与构象搜索
| 文档要求（`:82`） | 现状（证据） | 差距 |
|---|---|---|
| CREST/GFN2-xTB 对**独立活性物种**做构象搜索 | CREST GFN2 / `imtd_gc` / ewin 6.0（`defaults.yaml:431-439`；`censo_lite_runtime.py:83-138`）✔ | 只搜“变体产物/单一 precursor”（`v4_orchestrator.py:281-286, 431-589`） |
| r²SCAN-3c SP | B97-3c SP + CPCM(acetone)（`censo_lite_runtime.py:255-268`） | 方法要换 / 要新增 r²SCAN-3c 并列 |
| B97-3c 保留为另一带标识的选择 | 无“多 SP 并列”概念（`censo_lite.py:239-280` 单方法） | **需改**（M16） |
| 保留原构象、去重与失败统计 | ✔ `candidates` 全量入 manifest（`censo_lite.py:1440-1480`）；B97 失败即 `strict` 抛错（`:326-340`） | 基本可留 |
| 电子能排序 | ✘ 排序分是 `E(B97-3c)+G_rrho`（`:860-868`），`selection_basis="complete_s1_free_energy"`（`:1533-1536`） | **需改**（M13–M15） |
| 冻结保留构象规则，**避免含温度布居的截断** | ✘ `final_window_kcal=2.5` + `max_keep=10` 截断（`:1438-1443`），参考温度 298.15 K（`defaults.yaml:500`，算法内部固定值；实验温度属 T） | **需改**（M13） |
| 需要的电子性质输出 | ✘ S1 只存能量；无 HOMO/LUMO/电荷请求 | 需在 SP route 增加输出（配置 + 解析，属 F 侧消费） |

**判断：中等改写**（约 250–350 LOC）。去重/manifest/并行调度全部可留；必须改的是“排序分与截断规则”“一几何两 SP”“气相默认”。

### L3　PEB/PATH + XTB2 OptTS
| 文档要求（`:83`） | 现状 | 差距 |
|---|---|---|
| PEB/PATH 按边给初猜 | ✔ 但按“变体产物 + 形成键”给：ORCA GFN2 松弛扫描 + B97-3c 帧 SP + 拐点/膝点选择（`peb_engine.py:2321-2470`） | 需按**边**驱动（M03/M04） |
| ORCA XTB2 OptTS + NumFreq | ✘ 无 OptTS、无 Freq；`--alpb` 只出现在不可达 legacy 分支（`peb_engine.py:1287-1313`，`run()` 在 `:2762-2770` 早返回 ORCA 路径） | **纯新增层** |
| r²SCAN-3c EnGrad/SP | ✘ 只有 B97-3c SP 帧能量（`energy_refinement.py`） | 需 EnGrad（M38） |
| 同口径 R/INT 参考 | 部分：R 参考来自 S1 选择构象（`v4_orchestrator.py:1438-1461`） | 需同协议参考能 |
| 不得覆盖 L2 已验证记录 | ✘ 无 profile 级资产隔离（manifest 无 profile_id 维度） | 依赖 N04/N05 |

**判断：中等改写**（约 350–500 LOC）。扫描与选点可全留；需要“协议层”包装把同一引擎跑到 GFN2-xTB/NumFreq/OptTS。
**风险（未核实）**：ORCA 6.1.1 对 `GFN2-xTB` 是否接受 `NumFreq`；`method_registry` 中 `GFN2-XTB` 的 `self_contained=True`（`:230-238`）会抑制基组输出，适合 OptTS 但需实机验证。

### L2　标准机理
| 文档要求（`:84`） | 现状 | 差距 |
|---|---|---|
| r²SCAN-3c R/INT/P Opt/Freq | 现为 **B97-3c** Opt/Freq（`defaults.yaml:341-372`，`fidelity_profile.py:97-113`） | 纯配置可换（`composite_3c` 自含，`method_registry.py:191-199`） |
| TS OptTS/Freq | ✔ `route_ts=OptTS` + 独立 Freq + `valid_target_ts` 门槛（`engine.py:3099-3116`） | 配置 + 阈值复核 |
| 双向 IRC + 端点检查 | ⚠ 机制齐全但**只在救援**：`_rescue_int_via_irc`（`engine.py:2464`）、`classify_irc_endpoints`（`:2528`） | **需改**（M27/M28） |
| 同几何保留 r²SCAN-3c 与 ωB97X-3c 两套能量 | ✘ 单 `sp_method`（`fidelity_profile.py:296-298`；`defaults.yaml:373-383`） | **需改引擎**（M24–M26） |
| 分步路径多个 TS | ✘ 每变体单 TS（`v4_orchestrator.py:993-1044`） | 靠 N02 |

**判断：中等改写**（约 450–600 LOC）。三遍 DAG、canonical 选择、结构身份、热化学合成全部保留；改的是“多 SP + 强制 IRC + 多 TS 展开”。

### L1　锚点协议
| 文档要求（`:85`） | 现状 | 差距 |
|---|---|---|
| ωB97X-D4/def2-SVP 精修 | 方法已注册（`method_registry.py:235-244`） | 配置即可 ✔ |
| 小分子可选 def2-TZVP | ✘ profile 是**全局标量**，无按物种覆盖 | **新机制**（N02/N05） |
| RI-revDSD-PBEP86-D4/2021/def2-TZVPP SP | ✘ 未注册；`DSD-PBEP86` 条目 `aux_c=None`（`:160-168`），双杂化 RI 需相关辅助基 | 需新条目 + RI 配置（M37/N09） |
| 记录开放壳层/多参考风险 | ✘ 当前 `charge=0/multiplicity=1` 硬编码（`v4_orchestrator.py:1916-1917`） | M05 必须先做 |

**判断：中等改写**（约 250–350 LOC，其中几何层 0）。**最大不确定性**：`revDSD-PBEP86-D4` 的 ORCA 关键字与 RI 辅助基是否在 6.1.1 可直接用 —— **未核实**，必须靠渲染输入 + 一次单点实跑确认（本次审计禁止实跑）。

### 回答 §5 的核心问题：加 profile 就够吗？
**不够，但也不必重写。** 三档判定：

| 档 | 内容 |
|---|---|
| **纯配置** | L2 的几何/频率方法替换（B97-3c→r²SCAN-3c）、L1 的几何层（ωB97X-D4/def2-SVP）、所有溶剂/气相开关、超时与核数 |
| **中等改写** | L4 的“排序分与截断规则”+“一几何两 SP”；L2 的“双 SP + 强制双向 IRC”；L3 的 XTB2 OptTS/NumFreq/EnGrad 协议层；L1 的 SP 层与按物种基组覆盖；`plan_jobs`/`run_pending`/资产台账 |
| **重写** | **无**。`RefinementEngine` 的三遍 DAG、canonical 选择、身份判定、热化学合成可整体保留 |

---

## 5　profile 抽象层次评估（`fidelity_profile.py` / `defaults.yaml`）

**当前抽象：阶段级（stage-level），不是协议级。**
- `FidelityProfile` 是 `frozen dataclass`，62 个字段，**每个字段都是标量**（`fidelity_profile.py:265-351`）。
- 只认 `S3`/`S4` 两个 key（`:258-262`），`_STAGE_DEFAULTS` 只有两项（`:93-143`）。
- 读取路径是双写兼容：`has_refinement_stage = ... and not legacy_stage_cfg`（`:368`），即“同一 stage 只取一边”，天然排斥多档共存。

**新增 L1–L4 四档要改多少？**
- 数据层：`_STAGE_DEFAULTS` → 协议预设表（4 档 × 若干阶段）≈ 120–180 LOC
- 入口：`from_config(config, stage)` → `from_config(config, profile_id)` 且保留旧签名 ≈ 30–50
- 校验：profile-id 注册表 + 必填字段校验 ≈ 50–80
- 配置：`defaults.yaml` 新增 4 个协议块 ≈ 150–220（含把 `theory.*` 与 `refinement.*` 双写合并的清理）
- 测试：`tests/test_fidelity_profile.py` 等适配 ≈ 80–120
→ **约 430–650 LOC，属“中等改写”，不是加 4 个 dict 那么简单。**

**`theory` 段表达力够不够？——不够，缺三类能力：**
1. **一几何多能量**：`single_point:` 是单个 mapping（`defaults.yaml:366-371, 409-414`；`fidelity_profile.py:550-555`），L2 要求同几何保留 r²SCAN-3c **与** ωB97X-3c → 必须改成列表语义。
2. **按角色/按物种的覆盖**：L1“预登记的小分子可选 def2-TZVP”是**物种级**差异；现有 profile 是全局标量，`StructureRequest`（`models.py:10-43`）也没有 theory 覆盖字段。
3. **气相显式语义**：`_coerce_str(..., default="acetone")` 使 `solvent: ""` 回落丙酮（`fidelity_profile.py:472-475`），只有写成字符串 `"none"` 才被 `orca_interface.py:725-727` 当作无溶剂。**这是一个静默坑**：写 `solvent: null` 会得到丙酮，L4/L2 的“默认气相”会静默失败。

---

## 6　`plan_jobs` / `run_pending`：有没有可对标物？

**没有 obligation / 任务队列概念，属完全新写。** 证据：
- 全仓 `obligation|plan_jobs|run_pending` 命中仅在 V5 文档本身（`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md:87,136`）。
- `sqlite3` 在 `rph_core/` **0 命中** → §3 要求的“C 自有 SQLite 队列/租约/唯一键”是从零开始。
- 最接近的三块拼图，可作为新件的**叶子原语**，但都不构成义务图：
  1. `rph_core/v4_orchestrator.py:965-1065` 的 `structures: List[Dict]`——临时拼装的结构清单（无依赖边、无 profile 维度、无持久化）；
  2. `rph_core/utils/stage_scheduler.py:162-250` `run_structure_queue`——线程池 + 角色并发上限，**不持久、无租约、无重试**；
  3. `rph_core/utils/stage_progress.py::StageProgressReporter`——`register/finish_structure` 的状态面，只是 UI 事件。
- 现有“恢复”是**阶段整块**：`checkpoint.invalidate_from(stage)`（`v4_orchestrator.py:1300`），无按义务的 pending/running/done 状态机。

→ `plan_jobs` + `run_pending` + 资产台账 = **新写 1,300–2,000 LOC**（N01–N04 + N06），这是本任务里最大的一块。

---

## 7　文档点名的 7 个排查项：现状 / 是否冲突 / 改动量

| # | 排查项 | 现状（证据） | 与 V5 冲突？ | 改动量 |
|---|---|---|---|---|
| 1 | `v4_orchestrator._condition_metadata`（`:1910-1932`） | 取 `raw_row` 的 `solvent/temp_celsius/has_lewis_acid`；**`charge=0,mult=1` 硬编码**（`:1916-1917`）；结果进 `condition_signature` → `s0` 签名（`:238`）→ `s2` 签名（`:675`） | **冲突**：实验条件进入计算身份，改溶剂会连带失效昂贵 S2；且无法表达开壳层 | 60–100 LOC |
| 2 | `config/defaults.yaml` 的 acetone | **10 处** `solvent: acetone`：`:73,124,138,166`（legacy theory）、`:374,416`（refinement S3/S4）、`:438,447,644,690`（S1/S2） | **冲突**：V5 模型默认气相 | 30–60（改值）+ 计入 M35 |
| 3 | CENSO 的 acetone 默认 | `censo_lite.py:251` `ALPB(acetone)`；`censo_lite_runtime.py:261,268`（B97-3c SP）；`:300` mRRHO 三级 fallback 全 `acetone` | **冲突**：两处是 `cfg.get(..., "acetone")` 隐式默认，即使配置缺失也静默用丙酮 | 40–60 |
| 4 | PEB 的 `--alpb` | 字面 `--alpb` 仅在 **legacy xTB** 分支：`peb_engine.py:1287,1313,1371,1758`；现役 ORCA-GFN2 路径**不带** `--alpb`，溶剂来自 `defaults.yaml:644-645`（`solvent: acetone, solvent_model: ALPB`）+ ORCA 渲染 | **部分冲突**：事实是“S2 扫描默认 ALPB(acetone)”；`--alpb` 是死路径表述。另 `:1758` 读的是**已删除的 key** `theory.optimization.solvent` | 20–30 |
| 5 | ORCA 的溶剂块 | `orca_interface.py:724-737` `_render_route` 自动追加 `CPCM(Acetone)`；`:738-752` SMD 专用块；`:589-600` 半经验族强制 `ALPB` | **冲突**：全局自动插溶剂，`solvent: ""` 因 `_coerce_str` 回落不可达；只有字面 `"none"` 才关掉 | 30–50 |
| 6 | mRRHO 驱动的筛选 | 成功时 `score = E(B97-3c)+G_rrho`（`censo_lite.py:860-868`）；`_apply_final_selection` 用该 score 做 2.5 kcal 截断（`:1438-1443`）；`selected = rank1`（`:1503`）；`selection_basis="complete_s1_free_energy"`（`:1533-1536`） | **冲突（最实质的一处）**：这正是文档要“避免沿用”的温度布居截断 | 100–150 |
| 7 | 渲染后输入快照断言 | 仓内**无**任何 ORCA 输入快照测试（`tests/test_qc_hessian_rendering.py` 只测 geom 块字符串） | **缺口** | 120–180（N10 子项） |

---

## 8　可复用组件的“粒度兼容性”核实

| 组件 | 真实粒度 | 与“按边/按物种”兼容？ | 结论 |
|---|---|---|---|
| `qc_jobs.py`（645 行） | 单作业，无状态，`(spec, xyz, outdir, config)` | ✔ 直接按 obligation 调用 | **高复用**；缺 EnGrad / 多 SP / XTB2 语义 |
| `v4_checkpoint.py::V4Checkpoint`（535 行） | `stage` + `scope`（scope 实际取 `variant_id`/`precursor_s1`，`:373-436`） | ⚠ 只到“变体”级；`check_reuse` 依据 manifest 存在 + 签名 | **中复用**；物种/边级需新台账（N04）或把 scope 借用为 `f"{profile}:{asset}"` |
| `attempt_recorder.py`（86 行） | 每 `structure_dir` 一个记录器，attempt 目录不可变，续号（`:36-46`） | ✔ 1 obligation ↔ 1 structure_dir 天然对齐 | **高复用** |
| `stale_recovery.py`（672 行） | `classify_stage_recovery`（`:93`）+ `classify_structure_recovery`（`:209`）+ `recover_stage`（`:316`） | ⚠ 结构级已实现，但 orchestrator **只用于 s3/s4 且命中即整阶段失效**（`v4_orchestrator.py:1288-1309`） | **中复用**；需下沉调用（M12） |
| `superseded_archive.py`（87 行） | 整目录搬移 + `preserve` 白名单（`:42-46`） | ✘ 对单资产太粗；对“按义务重算”会造成整阶段归档 | **低复用**（仅阶段级） |
| `provenance.py` | 父 manifest / 原子映射 / run chain | ✔ | **高复用** |
| `stage_scheduler.py::resolve_stage_schedule` | 核数×worker≤nproc、mem×worker≤mem 校验（`:86-110`） | ✔ 可作 `run_pending` 的资源准入 | **中高复用**；缺“实测额外开销”，但 `censo_lite.py:1169-1200` 已有该模式的样板 |

---

## 9　验收项覆盖度

| 文档验收（`:89`） | 现状 | 覆盖 |
|---|---|---|
| 极小值 | `identity.classify_minimum`（`identity.py:490+`）→ `minimum_classification`（`engine.py:1202`）→ manifest（`engine.py:3550`） | ✔ **已覆盖** |
| TS 目标虚频振型 | `classify_ts`（`identity.py:17-78`）+ `_check_mode_alignment`（`:524+`）+ 硬门槛 `stationary_point_class=="valid_target_ts"`（`engine.py:3109-3112`）；振型载荷 `_build_ts_normal_mode_payload`（`:1298`） | ✔ **已覆盖**（阈值 `-50 cm⁻¹`、soft window `[-50,-10]` 可配） |
| IRC 双向端点身份 | 机制齐（`qc_jobs.run_irc:488`、`IRCJobSpec.direction="both"`、`classify_irc_endpoints`），但**只在 INT 塌缩救援**触发（`engine.py:1908-1915 → 2464`）；正常路径 `irc_status` 恒 `not_run`（`models.py:126`） | ✘ **未覆盖**（作常规定步） |
| S4 失败保留 S3 | 结构上成立：S3/S4 各自目录、归档只作用于**本阶段**目录（`engine.py:247-255`），无跨阶段删除 | ⚠ **部分覆盖**：无显式断言；`_write_run_manifest` 仍把 S3 标 `"complete"`（`v4_orchestrator.py:2040-2043`） |
| 删一份波函数只重算依赖作业 | ✘ 签名只哈希**输入**（`v4_orchestrator.py:2090-2105`）；全仓无 `.gbw` 追踪（仅 `orca_failure_classifier.py:131` 有错误枚举）；`_existing_structure_is_reusable` 只查 4 个文件的**存在性**（`engine.py:3687-3702`），连 hessian 都不查 | ✘ **未覆盖**（需 N04） |
| 相同任务中断重启复用有效资产 | ⚠ 阶段级可复用（`V4Checkpoint`）；结构级仅“partial rerun + 4 文件存在” | ⚠ 部分 |

---

## 10　文档对 V4 现状描述的准确性判定

| 文档陈述（行号） | 判定 | 证据 |
|---|---|---|
| “复用 `v4_orchestrator.py` 的变体遍历”（`:78`） | **准确** | 变体循环 `:431-589`；每变体 checkpoint scope `:1865-1908`；`_load_variants` `:1574-1600` |
| “复用 `censo_lite_runtime.py`…`peb_scanner.py`…`engine.py::RefinementEngine`…`fidelity_profile.py::FidelityProfile`…`qc_jobs.py`…`V4Checkpoint`”（`:78`） | **部分准确** | 全部存在；但 `peb_scanner.py` 只有 **10 行**、是 `PEBScanEngine` 的空壳转发（`peb_scanner.py:3,9-10`），真正要改的是 `peb_engine.py`（4,341 行）。按文档字面“复用 peb_scanner.py”会低估工作量 |
| “V4 已有按变体的计算和恢复”（`:78`） | **准确** | `checkpoint.mark_scope(variant_id, ...)` `:525,594`；`_variant_stage_signature` `:1887` |
| “单一 precursor”（`:78`） | **准确** | `precursor_smiles = canonical_precursor_smiles or mapped_precursor_smiles`（`:281-286`），只有 1 个 `precursor` S1 分支（`:301-345`） |
| “每个变体一个 TS 加可选 INT”（`:78`） | **准确** | `submit_ts` 单种子（`:993-995`）→ 单个 `{variant}_ts`（`:1019-1037`）；`submit_intermediate` 单个 `{variant}_int`（`:996, 1039-1065`） |
| “缺支路结构时回退主产物”（`:78`） | **准确** | `_load_variants` 无 registry → `product_major` + 主产物 SMILES（`:1578-1582`）；`branch_product_smiles or product_smiles`（`:1593`）；另有 legacy 共享 S1 回退（`:556-572`） |
| “既有 S3/S4 方法与附件不同”（`:78`） | **准确** | S3=B97-3c OPT/OptTS→r²SCAN-3c SP；S4=M062X OPT/OptTS/FREQ→wB97M-V SP（`defaults.yaml:65-175, 341-424`） |
| “`_condition_metadata` 需排查”（`:87`） | **准确且必要** | `:1910-1932`；电荷/多重度硬编码 `:1916-1917`；签名污染 `:238 → :675` |
| “config/defaults.yaml 的 acetone”（`:87`） | **准确** | 10 处（见 §7 #2） |
| “CENSO 的 acetone 默认项”（`:87`） | **准确** | `censo_lite.py:251`；`censo_lite_runtime.py:261,268,300` |
| “PEB 的 `--alpb`”（`:87`） | **不准确** | 现役 S2（ORCA-GFN2 扫描，`peb_engine.py:2321`）**不走** `--alpb`；字面 `--alpb` 只在不可达 legacy 分支（`:1287,1313,1371,1758`，`run()` `:2762-2770` 早返回）。真实排查对象是 `defaults.yaml:644-645` 的 `solvent: acetone/solvent_model: ALPB` |
| “ORCA 的溶剂块”（`:87`） | **准确** | `orca_interface.py:724-737` 自动追加 `CPCM(Acetone)` |
| “mRRHO 驱动的筛选”（`:87`） | **准确（本审计最重要的确认）** | 排序分含 `G_rrho(T)`（`censo_lite.py:860-868`），再用于 2.5 kcal 窗口截断（`:1438-1443`）与 `selected=rank1`（`:1503`） |
| “`_write_run_manifest` 改为逐个核销 R/INT/TS/P”（`:89`） | **准确** | 现为 stage 级 `{status, manifest}` + 计数（`:1964-2075`），S3/S4 状态恒 `"complete"`（`:2040-2053`） |
| “复用 `attempt_recorder`、`stale_recovery`、`superseded_archive` 和结构级重试”（`:89`） | **部分准确** | `attempt_recorder` ✔ 结构级；`stale_recovery` 有结构级 API 但 orchestrator 只用 s3/s4 的**阶段级**（`:1288-1309`）；`superseded_archive` 是**目录级**，与逐资产重算不匹配 |
| “5 个测试文件共 55 通过、4 失败；失败因 `object.__new__` 构造 orchestrator 时缺 `rerun_failed_s3` 或 `rescue_only`”（`:142`） | **准确（已复现）** | `python3.11 -m pytest` 5 文件 → **55 passed, 4 failed**（1.21 s），失败 4 项正是 `test_s0_record_restore.py::...s0_is_written_before_s1...`、`test_v4_variant_orchestration.py` 的 3 项；`object.__new__` 见于 `tests/test_s0_record_restore.py:86`、`tests/test_v4_variant_orchestration.py:35`，触发点 `v4_orchestrator.py:172`（`self.rerun_failed_s3`）与 `:1110`（`self.rescue_only`） |
| （未提及但重要）本机默认解释器 | **文档遗漏** | `python` = **3.9.25**，导入 `rph_core.v4_orchestrator` 即 `TypeError: unsupported operand type(s) for \|`，因 `rph_core/steps/step3_lowlevel/__init__.py:25` 缺 `from __future__ import annotations`；必须用 `python3.11` 才能跑测试 |

**总评：描述准确性 = 准确偏上（16 项陈述中 13 项准确、2 项部分准确、1 项不准确，另 1 项重要遗漏）。** 唯一明确的错误表述是“PEB 的 `--alpb`”；两处会低估工作量的是“复用 peb_scanner.py（实为 10 行壳）”与“superseded_archive 可用于逐资产恢复”。

---

## 11　结论

### 11.1 新增 / 修改量
| 口径 | 新增 LOC | 修改 LOC | 合计 |
|---|---|---|---|
| 乐观（薄壳复用 `RefinementEngine`，无 SQLite，L4+L2 先行） | 1,600–2,000 | 1,000–1,400 | **2,600–3,400** |
| 基准 | 2,300–3,400 | 1,800–2,500 | **4,100–5,900** |
| 悲观（义务图 + SQLite 租约 + 全资产依赖闭包 + 四档协议 + 快照/验收全量） | 3,500–4,500 | 2,400–3,200 | **5,900–7,700** |

**修改点：39 处 / 12 文件**（语义性 27 处）。分布：orchestrator 12、S1 8、S2 3、S3/S4 引擎 5、profile+config 5、utils 4、兼容 2。

### 11.2 人力估算
| 工作包 | 乐观 | 悲观 |
|---|---:|---:|
| `plan_jobs`（图→义务展开、E_ref、分步路径） | 4 | 10 |
| `run_pending`（派发、资源准入、重试、幂等） | 3 | 9 |
| 资产台账 `qc_asset.v1` + 依赖闭包（删波函数重算） | 3 | 8 |
| L1–L4 profile 体系 + 一几何多 SP + 按物种覆盖 | 4 | 9 |
| S1/L4 改写（气相、r²SCAN-3c、冻结保留规则） | 2.5 | 5 |
| S3/L3 协议层（XTB2 OptTS+NumFreq、EnGrad） | 2 | 7 |
| L2 强制双向 IRC + 端点验收 | 2.5 | 5 |
| `_write_run_manifest` 逐资产核销 + 状态降级 | 1.5 | 4 |
| 溶剂/气相审计 + 渲染输入快照断言 | 1.5 | 3 |
| 测试修复（含 3.9 导入）+ 回归 + 与 P/F 联调 | 2 | 6 |
| **合计** | **26** | **66** |

**对外报：乐观 26 人日 / 最可能 34–40 人日 / 悲观 66 人日。**（悲观列 = 每包取上界，按完整 §3 缓存契约落库 + SQLite 租约 + 全资产闭包；乐观列 = 首批只做 L4+L2、义务图先落 JSON、无 SQLite；最可能 = 混合，即义务图与资产台账做全、L3/L1 先出 profile 后补验证。）

### 11.3 置信度：**中**
- **高置信**（已读源码 + 已复现测试）：文档对 V4 三条假定（单一 precursor / 每变体一个 TS / 缺支路回退主产物）全部成立；mRRHO 驱动的温度截断确实存在；`plan_jobs`/`run_pending` 无对标物；验收 5 项中 2 项已覆盖、2 项部分、1 项缺失。
- **中/低置信（未核实）**：ORCA 6.1.1 对 `GFN2-xTB + NumFreq`、`ωB97X-3c`、`RI-revDSD-PBEP86-D4/2021` 的实际可用性与关键字写法；双杂化 RI 辅助基（`def2-TZVPP` + aux C/J）的渲染正确性。这三项都需一次真实单点/频率实跑确认，本次审计被禁止实跑，故只标注风险、不计入工期确定性。
- 人力估算的方差主要来自“义务图要不要真落 SQLite 租约”这一项（单项 6 人日差）。

---

### 附　审计边界声明
只读。未修改任何源码，未创建除本文件外的任何文件，未运行 ORCA/CREST/xTB 真实作业，未提交作业，未 git 提交。唯一执行的动态操作是 `python -m pytest`（只读回归，写入系统临时目录），用于核验文档 `:142` 的 55/4 基线。凡标注“未核实”者，均为需要真实 QC 输出才能定论的事项。
