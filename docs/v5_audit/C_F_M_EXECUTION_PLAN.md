# V5 stage-1：C / F / M 三线现状核查与实施方案

> 日期 2026-12-04 · 基线 `main @ b78a5bf` + 工作树未提交改动（`executor.py`、`geometry.py`、`defaults.yaml`）
> 范围：C = `rph_core/v5/planning/`、F = `rph_features/`、M = `rph_ml/`（架构规范里的 RPH-M）。
> P（`rph_core/v5/mechanism/`）不在本文写作用域内，只作为依赖出现。
> 本文所有数字都是本轮在本仓库实测的，可复核命令见 §8。

---

## 0　三句话结论

1. **代码已经不是瓶颈了。** C 的真实执行器已接 `rph_core/utils/qc_jobs.py`，batch2 正在用真 ORCA 逐行跑 L4→L3→L2；F 用 row_039 当前资产能出 **37/41** 行（QC 调用 0），但 F3 的 TS 距离读错了几何（§4.2）；M 的 B0–B3、身份桥、消融、选择性都已在。V5 测试 **290 passed, 1 skipped, 1 xfailed**（含 F0/C2c/C2d/C11/C15/C16 修复）。
2. **真正的瓶颈换成了两件事**：① **化学去重**——全表 28 条路径只有 **11 条不同化学**，而 `plan_jobs` 直接展开会算出 **3.4×** 的重复作业；② **P 的竞争路径缺失**——28 条 pathway 全是 `main`，F4 与选择性标签没有数据源。
   （协议口径已由用户拍板：**当前 L4/L3/L2 组合即标准机理**，不再另起 `L2f`，见 §2 D1。）
3. **全表规模比看上去小一个量级**：11 条化学边 × 每个边约 24 个义务（L4 4 + L3 6 + L2 14，三物种行更多）≈ **260–300 个作业**；batch2 的 9 行已覆盖其中 9 条，`row_039` 已按契约 L2 跑完，真正没起步的只有 `row_051` 和 L1 锚点。

---

## 1　事实基线

### 1.1 代码与测试

| 项 | 实测 |
|---|---|
| V5 全量测试（`tests/test_v5_*.py` + `tests/test_orca_population.py`） | `290 passed, 1 skipped, 1 xfailed in 57.36s` |
| C 执行链 | `rph-c run --real` → `executor.py` → `qc_jobs`（ORCA/CREST/xTB），产物落盘、哈希入账 |
| C CLI 默认 | `run` 默认 dry-run，`--real` 才真跑（已修好早期「默认全失败」） |
| 台账 | `job_state.sqlite`（WAL / 租约 / `max_attempts` 重试 / `job_attempts` 审计） |
| F 公开面 | `rph-f extract --graph --assets（可重复）--out`，重提取 `qc_calls=0` |
| M 公开面 | `import-workbook / link / fit / evaluate / coverage`；消融在 `evaluate` 里，没有独立子命令 |

### 1.2 进行中的真实批（`batch2_20261204`）

| 行 | 覆盖化学 | 状态（19:5x） |
|---|---|---|
| row_003 / 013 / 032 / 006 | 各自 1 条 | L4 完成；006 的 product 因 `RDKit could not embed` 导致 conformer_search + SP 两个作业失败；013 的 L3 `ts_opt` 连续 2 次「未收敛」 |
| row_027 / 034 / 035 / 036 / 052 | 各自 1 条 | L4/L3 排队或进行中 |
| row_039 / row_051（`recompute_20261203`） | 各 1 条 | **L4/L3/L2 全绿**（14/14、6/6、4/4，0 failed）：row_039 5 h 12 min，row_051 8 h 55 min；ΔE‡ 30.47 / 39.49 kcal/mol，IRC 双向 ok |

批的驱动脚本（`batch2` 的 `run_row.sh` / `lsf_job.sh` / `status_batch.py`，`recompute_20261203` 的 `run_row.sh` / `status.py`）都只在 `.v5_local/` 下，**没有入库**（C4）。

### 1.3 全表口径（用 P 当前产物实测）

| 指标 | 数值 |
|---|---|
| 源表行数 | 50 |
| `compile_graph` 产出 pathway | 28（全部 `kind=main`） |
| 进 `review.unresolved` | 22（19 `stoichiometry_mismatch` + 3 `template_mismatch`） |
| **不同化学的边**（按 `identity_hash` 去重 reactant/product 集合） | **11** |
| 其中重复最多的一组 | rows 013–026 共 **14 条路径 = 1 条化学**（#10–23 同一底物的 14 个条件） |
| 第二组 | rows 027–031 共 **5 条路径 = 1 条化学**（#24–28） |

### 1.4 `plan_jobs` 的去重现状（本轮实测）

```text
L4: obligations=112  unique_job_key=112  chemical_ideal=42   → 2.7× 重复
L2: obligations=416  unique_job_key=416  chemical_ideal=124  → 3.4× 重复
```

原因：`rph_core/v5/planning/obligations.py` 的 `_species_identity()` / `_step_identity()` 把
`species_id` / `step_id` / `pathway_id` 写进了缓存键。P 按契约「跨行相同化学结构不去重」保留
row 级 id，于是同一化学在各 row 下得到不同 `job_key`。这与计划 §3「单物种键由标准化立体结构、
电荷和自旋确定；孤立新增副边时已有物种和其他边应命中缓存」**直接冲突**。

### 1.5 F 的真实产出（row_039，当前资产，重提取）

| 指标 | 值 |
|---|---|
| 特征行数 | **41 行** = 物种 2×15（F1 5 + F2 10）+ 路径 1×9（F3）+ 竞争对 1×2（F4）；共 26 个 feature_id |
| `ok` | **37** |
| `missing` | **4** |
| 缺失项 | `F1.center_bond_order`（reactant 侧：`reaction_center_bond_absent_in_species`）；`F2.preorganization_energy_kcal`（product 侧 `zero_hits`）；`F4.delta_delta_*` ×2（`no_competition_path`） |
| 旧 bundle（`f_final` / `f_merged`） | **已过期**：7 缺失，且 `f_merged` 的 HOMO 来自 `archive/pre_gas_20261203/` 的 CPCM(acetone) 资产，与现在的气相口径混在一起 |

结论：`a09e849` 的 ORCA 布居解析**已经生效**，F1 电荷/键级在真实资产上能出；旧 bundle 必须重提取作废。

**但「ok」不等于「对」**：本轮独立复核发现 F3 的 TS 成键距离读的是 `input.xyz`（OptTS 的种子帧），
不是 `opt.xyz`。实测同一条边：`input.xyz` 给 2.275 / 2.275 Å（异步性 4.5×10⁻⁷），
`opt.xyz` 给 2.329 / 2.0048 Å（异步性 **0.324**）。状态全是 `ok`，值是错的。详见 §4.2。

### 1.6 M 的真实产出

| 指标 | 值 |
|---|---|
| 观测 / 可训练 | 50 / 41 |
| 分组 / 折 | 13 组、5 折（`fold_fingerprint` 已存） |
| B0 MAE | 18.11 pp |
| B1 MAE | 21.37 pp |
| B2 MAE | **18.11 pp（与 B0 逐位相同）** |
| B3 MAE | 23.34 pp |
| 选择性 | 4 条 dr（1:1、>20:1、>20:1、12:88）＝2 点 + 2 界；`SEL_B0` 留一，n=2 |
| 身份桥 | 118 个实体：106 linked / 12 unmatched；覆盖 28 个 observation |

**M 的真实天花板比 41 更低**：41 个点标签里只有 **23 个落在可编译行上**（覆盖 **7/13** 个标签组），
另外 6 组共 18 行完全在 graph 之外（P 的 22 条 unresolved）。所以即便 C 把 11 条化学边全跑完，
B2/B3 的外层组 CV 也只有 7 组——这一点必须写进报告的分母。

**B2≡B0 不是 bug，是覆盖率**：只有 row_039 一条边有真实特征，其余观测 join 不到任何本征特征，
Ridge 退化为均值。但 `fit` 仍然报 `status=ok`、`B2 n=41`，这是最危险的一处「看起来像真结果」。

**折的实际结构**：按行数均衡把两个最大的组（14 行、10 行）各自独占一折，5 折实际是
**2 个 LOSO + 3 个小折**（组数 1/1/4/5/6）；13 组里 7 组只有一个标签，占 `macro_mae` 权重的 66%。

**全表 `evaluate` 从未跑通**：`.v5_local/w4_chain/eval/evaluation.v1.json` 是 `n_trainable=1` 的退化产物，
且退化分支丢字段（无 `n_observations`、`fold_fingerprint`、`ablation`、`selectivity`、`restricted_labels`）。

---

## 2　必须先拍板的三个决定

### D1　协议口径 —— **已定（2026-12-04，用户拍板）**

**当前 `config/defaults.yaml` 的四档组合就是标准机理**，不另起 `L2f`、不回调 r²SCAN-3c 全表：

| 等级 | 标准口径（现行实现） |
|---|---|
| L4 | CREST/GFN2-xTB 构象搜索 + **HF-3c** 单点排序，气相 |
| L3 | XTB2 PEB 扫描 + OptTS/NumFreq + **r²SCAN-3c** SP，气相 |
| L2 | **B97-3c** Opt/OptTS/Freq/IRC + **r²SCAN-3c** 主单点 + **wB97M-V/def2-TZVPP** 桥接单点，气相 |
| L1 | ωB97X-D4/def2-SVP + revDSD-PBEP86-D4/2021（锚点，未跑） |

补两条口径纪律：
1. **契约文档 §3.2 的 L2 描述要同步改成这张表**，否则代码与契约继续互相打脸；
2. 交付报告写「L2（B97-3c 几何 / r²SCAN-3c SP / wB97M-V 桥）」而不是裸「L2」，`coverage.v1.json` 记录 `profile_id`。
   绝对能量不可跨方法混用（wB97M-V 只作相对值）。

### D2　竞争路径归谁

F4 与选择性都要求同一反应物、不同产物的 A/B 路径对（`kind=competitive|stereo_branch|regio_branch`，
`endpoint_basis=explicit_product`）。P 当前 28 条全是 `main`，`#2`/`#31` 的双产物行、`#24–28` 的两产物
都没被拆成两条 pathway。**这是 P 的交付项，C/F/M 无法伪造**。需要向合作者提的三个具体请求：

1. `#2`、`#31`：一个来源行两个显式产物 → 两条 pathway，标 `main` + `competitive`；
2. `#24–28`（同底物两产物，dr 1:1 / >20:1 / 12:88）→ 建立 A/B 顺序（`pathway_a`/`pathway_b`）并写进
   `approved_edits`；
3. 在 `graph.review.pending_branches` 里登记「dr 值不足以确认分支身份」的行，别让 T 拿 dr 反推结构。

### D3　L1 锚点范围

计划 §7 要求 L1 只做**预登记的锚点**（按反应类型和资源登记），不做全表。建议 3 个：

- 一个小分子（< 20 原子，`def2-TZVP` 可选口径）；
- 一个分子内体系（#3）；
- 一个竞争对（等 D2 落地后选 #24–28 或 #31）。

当前 L1 **一次真跑都没有**（row_039 `L1 status=missing`），只有 `docs/v5_audit/ORCA_METHOD_PROBE.md`
的水分子/单点探针。第一步是标定单行墙钟，再决定锚点数量。

---

## 3　C 线（`rph_core/v5/planning/`）

### 3.1 已经做完、不要重做的

- 规划纯函数：两次 `plan` 逐字节一致；依赖拓扑；气相 `solvent=""`；L1–L4 四档读配置。
- 执行：真 `qc_jobs` 路由、真实几何（RDKit 嵌入保留映射序 + prior `geometry_index.json`）、
  TS 种子来自 V4 S2 选择器、L4 product 构象系综、`--prior` 跨层几何。
- 台账：幂等、租约、重试、`job_attempts`、失败隔离（一个分支失败不拖垮其余）。
- 失败处置：`recheck`（IRC 端点重判，dry-run 默认、`--apply` 先备份）、`superseded` 归档。
- 稳健性审计的 6 个 high/medium bug 已修（真实 run 复用合成资产、重复 job_key、非法资产、重试保留 done）。
- 未提交的两个正在做的事：**TS 种子多帧回退**（`ts_seed_fallback_frames: 2`，解决 row_013）与
  **双分子步骤的梯状嵌入**（解决 row_036 的 0.47 Å 碰撞）。

### 3.2 待办（按优先级）

| ID | 任务 | 为什么 | 改哪里 | 验收 |
|---|---|---|---|---|
| ~~C1~~ | ~~协议命名落地~~ | **已定：现行组合即标准（D1）**，只剩契约文档 §3.2 同步 | `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md` | 契约表与 `defaults.yaml` 一致 |
| ~~C2~~ | ~~合并 TS 回退 + 双分子嵌入~~ | **已合并**：`bd9f21e`（bimolecular ladder + post-peak seed sweep），`9b13d84`（两条 stale peb_scan 断言） | — | 全量 `pytest tests/test_v5_*.py` = **281 passed, 1 xfailed** |
| **C2b** | row_006 重跑验证 | 嵌入兜底已随 `bd9f21e` 合入，但该行还没用新代码重跑 | 见 §3.3 C2e | 4/4 done |
| **C3** | **化学身份去重**（最高性价比） | 全表 3.4× 重复算；14 条同化学路径各算一遍 | `obligations.py::_species_identity/_step_identity`：缓存键去掉 `species_id`/`step_id`/`pathway_id`，改用 `identity_hash` + 角色 + 电荷/多重度；step 用 reactant/product 身份集合 + map 空间 bond edits | 全表 L2 `plan_jobs` 的 `unique_job_key` 从 416 降到 ≈124（±5%）；同一 obligation 仍能追溯到原文行 |
| **C4** | 批量编排入库 | 现在只有 `.v5_local` 里的 shell，换机器就没了 | 新增 `scripts/v5/batch/`（`run_campaign.py` + 行配置 + 状态汇总），复用现有 CLI | `--dry-run` 能在空目录复现整批；状态表输出每行每层 done/failed |
| **C5** | L1 锚点首跑与成本标定 | L1 完全没跑过，交付缺「锚点」这一栏 | 用 `rph-c run --real --prior <L2>`，选 D3 的 3 个体系 | 3 个锚点的 L1 资产 + 实测墙钟表；与 L2 的配对能量差 |
| **C6** | 22 条未解析行交回 P | `review.unresolved` 里的 19 条化学计量不符 + 3 条模板不符，C 不能自己补 | 生成 `handoff/unresolved_rows.v1.json`（行号+原因+原文结构对） | P 确认接收；每行有处置结论 |
| **C7** | 异常端点回传机制 | 计划 §5 要求「IRC 异常端点返回 P 复核」，当前没有通道 | `recheck.py` 产出 `endpoint_mismatch` 清单；`run_manifest` 汇总 | 构造一个端点错配案例，能生成待复核条目而不是静默标记 done |
| **C8** | 遗留并发/审计 bug | BUG-4（`--resume` 是死参数）、BUG-5（租约 900 s 短于 ts_opt 数小时）、BUG-6（完成写入无 fencing）、BUG-7（attempt asset id 悬空）、BUG-12（同目录混等级） | `store.py`、`runner.py`、`cli.py` | 单进程批不阻塞；但一旦要并行/断点重启必须修 BUG-5/6 |

### 3.3 第二批待办（本轮深度审计新增，按阻塞程度）

| ID | 任务 | 为什么（证据） | 验收 |
|---|---|---|---|
| ~~C2c~~ ✅ | ~~real 资产的 `evidence` 补 F1/F3 结构化字段~~（已做：新增 `rph_core/utils/orca_population.py`，SP 资产带 HOMO/LUMO/Mulliken/Mayer/反应中心原子）：`homo_hartree/lumo_hartree/charges/charge_model/bond_orders/reaction_center_atoms/forming_bonds/forming_distances_angstrom` | 契约 §3.2 要求；当前 real asset 只有 `natoms/converged/frequencies`。F1 现在靠解析 `.out` 才拿到电荷（能跑但绕过了证据面），F3 的 `forming_distances` 走不到 evidence 分支 | `rph-f extract` 的 `missing_summary.by_reason` 不再出现 `missing_charge_output`/`missing_bond_order_output` |
| ~~C2d~~ ✅ | ~~`refinement_manifest` 按资产真值写~~（已做：`fidelity` 区分 dry/real、real 写 `run_id`、TS 分类与 IRC 状态取自 evidence；real 资产补齐 `created_utc`/`error`/`charge`）：`fidelity` 区分 dry/real、`run_id` 不能是 `None`、频率为空时 TS 分类不得恒写 `valid_target_ts`；real asset 补 `created_utc`/`error`，dry/real 用同一构造函数 | `assets.py:700-729` 把真资产也标成 `v5_stage1_dry_run`、`frequencies_cm1=[]` 却写 `valid_target_ts` | 新增断言；对 recompute row_039 L2 的 IRC 资产复算 |
| **C2e** | row_006 用当前工作树重跑 L4 | `_relaxed_nitrogen_copy` 已在内存里复现该产物可嵌（55 原子/26 map），但行没重跑 | `rph-c run --real` 该行 4/4 done |
| **C9** | step-bound TS 的电子态：`_emit` 里 `charge/multiplicity` 恒 0/1 | `obligations.py:471-472`；双分子/带电边会跑错电子态 | 带电 fixture 的 obligation 断言 |
| **C10** | IRC 方向与 peb_scan 参数读配置 | `direction="both"` 硬编码（`executor.py:1364`）；scan 2.8/4.0→1.70×13 硬编码（1135/1153） | 改 `v5.planning.irc.directions` 后渲染的 spec 断言 |
| ~~C11~~ ✅ | ~~ORCA 资源单源~~（已做：`_qc_spec` 从 `v5.resources` 写 `nproc/memory/maxcore`，CREST 用 `cores_per_worker`） | `%pal/%maxcore` 来自 V4 `resources.nproc/mem`（`qc_jobs.py:29-30`），`--resources` 只写进 run_manifest；V5 的 `cores_per_worker` 只管 CREST 与批宽 | 把 v5 与 V4 配成不同核数，断言 ORCA `%pal` |
| **C12** | `validate_asset_file` 接进 `run_pending` 收尾 + `rph-c validate` 子命令 | 校验器本身很硬（单位/能量/虚频/IRC 端点/重复 done），但 **run_pending 从不调用**（只调 shape 级 `validate_qc_asset`） | 构造非法资产 → run 拒绝或标注；`rph-c validate` 退出码 2 |
| **C13** | `run_manifest` 逐资产核销 R/INT/TS/P，并接 `LEVEL_REQUIRED_JOB_TYPES` | 现在缺某物种 `geometry_opt` 仍判 `complete`；`LEVEL_REQUIRED_JOB_TYPES` 定义后全仓无人用 | 删掉一个 done 资产后 status 不得仍是 complete |
| **C14** | `obligations.v1` / `run_manifest.v1` 补 contracts 常量 + validator | 两个 schema 没有 `SCHEMA_*`、没有 validator；`run_manifest.v1` 常量只在 runner 里 | `from contracts import *` 覆盖；非法 payload 抛 `ContractError` |
| ~~C15~~ ✅ | ~~`review_status != approved` 时不得静默只跑参考作业~~（已做：`status=incomplete` + `mechanism.incomplete_reason`，CLI 退出 3） | 实测：路径全非 approved → 只出 4 条参考作业、无 TS、`status=complete` | 该情形返回 `incomplete`/非 0 退出码并在 manifest 写原因 |
| ~~C16~~ ✅ | ~~`job_key` 的哈希稳定性~~（已做：叶子化 `v5_job_key.v2`，键只含化学；`content_hash` 递归剔除 `review_status/notes/source_rows`） | `job_key` 嵌 `graph.content_hash`，而 `content_hash` 只排除**顶层**键；嵌套 `review_status` 仍在哈希内 → P 把 pending 改 approved 会让整批失效、全部重算 | 改 `review_status` 后 job_key 不变；补测试 |
| **C17** | `path_scan` 死类型 | 在 `JOB_TYPES`/`EXPECTED_ARTIFACTS` 里但无 handler、无任何 level 规划 | 删除，或实现并规划 |
| **C18** | `geometry_index.json` 改相对路径并进 contracts | entries 是绝对路径（`executor.py:372`），run 目录不可搬迁；schema 不在 contracts | 移动 run 目录后 resume 仍能命中 |
| **C19** | 并发：`width` 算了没用，两层循环仍串行 | `runner.py:442-444` | 两 worker 的 run 不被租约互相掐死（依赖 C8） |
| **C20** | `optional_jobs` 真规划（L4 b97-3c、L1 def2-TZVP） | `optional` 恒 False，配置里的可选作业从不出现 | plan 输出含 `optional=true` 的义务，默认跳过、显式开启才算 |

> **迁移提示（本轮哈希规则改动的代价）**
>
> C16 改变了 `job_key` 的组成（`v5_job_key.v2`，不再含 graph 身份）与
> `content_hash` 的剔除规则（递归剔除 review 元数据）。因此：
> 1. 已存在的 `.v5_local` 图文件里的 `content_hash` 是旧规则算的，`plan`/`run` 会报
>    `content_hash does not match`——需要用 `rph-p compile` 重新编译（纯计算，几秒）；
> 2. 旧 run 目录的资产是 v1 键的历史产物，C 的 `resume` 会当作不同作业**重算**，不会静默复用；
>    但 **F/M 仍然可以直接消费这些资产**（它们不读 `job_key`），重新提取即可——
>    row_039/row_051 那 14 小时算力没有作废，只是 C 的缓存身份变了；
> 3. 新协议 `L2（B97-3c/r²SCAN-3c/wB97M-V）` 的资产不受影响，仍可读。

### 3.3 失败处置顺序（现在就该做的运维动作）

1. 把 batch2 每行的 `logs/*.log` 与 `run_manifest.v1.json` 汇总成一张「行 × 层 × 失败 job_type × 错误分类」表；
2. 失败分三类，处置完全不同：
   - `ts_opt` 未收敛 / 虚频不对 → 种子策略（row_013）；
   - `RDKit could not embed` → 几何兜底（row_006 的稠合多环产物）；
   - IRC 端点错配 → `recheck` 重判或回传 P（计划 §5 要求）。
   当前三类各已出现至少一例；
3. 失败率 > 20% 的 job_type 先修执行器，再铺全表——否则 11 条边会变成 11 次同样的失败。

---

## 4　F 线（`rph_features/`）

### 4.1 已经做完的

- F1–F4 共 26 个 feature_id 的定义与单位；长表三张（species/path/pair）列契约对齐 `contracts.py`。
- `missing` 语义（`status` + `reason`）区分「缺失」与「0」（如 `hit_ratio=0` vs `missing`）。
- 资产合并（`--assets` 可重复）、相对路径解析、CREST 系综读取、ORCA Mulliken/Loewdin/Mayer 解析。
- F3 从 `refinement_manifest` 校验 schema/几何哈希/层级/两端身份；step 级 TS 资产回退；多步 ΔE‡ 求和。
- 重提取 `qc_calls=0` 有测试。

### 4.2 本轮独立复核的两个硬问题

**(a) F3 的 TS 几何取错文件（P0，已复现）**

`rph_features/sources.py::asset_geometry()` 用 `find_asset_file(kinds=_GEOMETRY_FILE_KINDS)`，
而后者**按 `files[]` 声明顺序返回第一个**匹配项；C 的真实执行器恒把 `input_xyz` 写在 `opt_xyz` 前面。
于是 `paths.py::_collect_distances()` 拿到的是扫描种子帧。实测：

```text
input.xyz  (2.275, 2.275)  → 异步性 4.48e-7      ← 现在报的
opt.xyz    (2.329, 2.0048) → 异步性 0.324        ← 应该报的
```

后果：「TS 异步性」在真实数据上恒为 0，且与骨架无关——这条特征会把「同步协同」写死进训练集。
修法：`asset_geometry` 优先 `opt_xyz`/`final_xyz`，其次 `input_xyz`；或在 `_collect_distances` 里显式按
`opt_xyz → final_xyz → input_xyz` 排序。验收：row_039 断言 `asynchronicity≈0.324`。

**(b) F2 的相对能是「CREST 旋钮读数」（P0，已复现）**

实测 `relative_energy_span_kcal = 9.998 / 9.933`，而 L4 的 `energy_window_kcal = 10.0`——
这两列基本等于 `--ewin`；且 F2 的能量是 `crest_conformers.xyz` 帧注释里的 **GFN2-xTB 绝对能**
（−65.0253 Eh），与 F1/F3 的 r²SCAN-3c 不是同一方法栈。`n_valid_conformers`(=874/338)、
`n_hit` 也随 CREST 采样规模线性放大。

这不是 bug，是**协议描述符混进了本征特征**。二选一：
(a) 在 spec 里标成 `protocol_descriptor` 并在 M 的消融中排除；
(b) 让 C 产 per-conformer SP，F2 的 `conformer_job_types` 加上 `single_point`，span 才代表能量差。

### 4.3 待办

| ID | 任务 | 为什么 | 改哪里 | 验收 |
|---|---|---|---|---|
| **F0** | **F3 几何来源修正**（P0，见 §4.2a） | 异步性恒 0 | `sources.py::asset_geometry`、`paths.py::_collect_distances` | row_039 `asynchronicity≈0.324`；构造 input/opt 距离不同的 fixture |
| **F1** | **资产可追溯性守卫** | `f_merged` 引用了 `archive/pre_gas_20261203/` 的 CPCM 资产，且 `source_asset_ids` 不在当前任何 `qc_asset.v1.json` 里；跨 run/跨相混合会静默污染训练集 | `sources.py`：解析资产时记录 `run_id` + `energy.reference`；混合相/混合 run 要么拒绝，要么在 `features.v1.json` 标 `mixed_reference=true` | 构造「L4 气相 + L2 CPCM」输入 → 明确报错或打标；正常输入不受影响 |
| **F2** | F1 电荷/键级的腿要收尾 | 真实资产已能出（37/41），但旧 bundle 还在被消费；reactant 侧 `reaction_center_bond_absent_in_species` 的语义没定 | `specs.py`/`charge.py`：定义「反应物里尚未成键的中心键，键级记 0.0 还是 missing」并写进 spec 注释 | 两种取值各有一条测试；文档写清选择 |
| **F3** | **bridge 能量维度** | 计划 §7 要「L2 bridge / L2 同几何换 SP」对照，但 F 每个特征只出一行（按 `level_priority` 选一层），同几何的 ωB97X-3c/wB97M-V 能量不会作为独立特征出现 | `paths.py`/`extract.py`：同一 `step_id` 下按 `profile_id+method` 出多行（schema 已有 `level`/`profile_id` 列，不用改契约） | 同一 TS 几何产出 r²SCAN-3c 与 wB97X-3c 两行；M 能按 `profile_id` 分开取 |
| **F4** | F2 降级语义 + 协议伪影（见 §4.2b） | 声明文件不可读时会回退成「1 个构象」，产出 `n_valid=1 / span=0 / mean=0` 且**全是 `status=ok`**；`span≈--ewin` | `conformal.py::collect_conformer_ensemble`：不可读 → `missing/conformer_ensemble_unreadable`；span/mean 标 `protocol_descriptor` 或改用 DFT 相对能 | 声明文件缺失时 F2 全 missing；文档写清 span/mean 的语义 |
| **F5** | F2 预组织能的零命中语义定稿 | product 侧 `forming_distance < 1.75 Å` 规则天然零命中；这是化学事实，不是 bug | `specs.py` 注释 + `missing_summary` 里单列 | 文档；M 的消融把该列置零/丢弃有明确依据 |
| **F6** | F4 竞争对（阻塞） | 依赖 D2 | `pairs.py` 已实现 `ΔX_AB`，等 P 出 A/B；补 `energy.reference` 同参校验 | 交换 A/B 变号测试已有；接真实 A/B 后出非空 pair 表 |
| **F7** | 可审计字段 | `method`/`charge_model` 在 `extract.py::_rows_for` 被丢弃；3 个真实发射的 reason code 不在 `MISSING_REASONS` 里（`reaction_center_bond_absent_in_species`、`ambiguous_reaction_center`、`forming_bonds_unindexed`）；manifest 端点身份没和 step 两端比对；`read_orca_orbital_energies` 取**第一个** `ORBITAL ENERGIES` 块（优化输出有两块，第一块是初始几何） | `extract.py`、`specs.py`、`paths.py::validate_manifest`、`charge.py::read_orca_orbital_energies` | 词表遍历测试；provenance 落 `feature_methods`；端点错配 → `endpoint_identity_mismatch`；两块 `.out` 断言取最后一块 |
| **F8** | 混合 profile 与合成值可辨 | `profile_id` 被拼成 `"A+B"` 字符串，F4 的「同 profile」无锚；表里没有 per-row `synthetic` 标记，而 T 只读 parquet | `extract.py` 每行保留原始 profile；与 lead 商定是否加列 | T 能在 `synthetic_assets>0` 时拒绝训练 |
| **F9** | coverage / missing 汇总对接 M | M 的 `feature_report` 已读 `missing_summary`，但 coverage 的「机理完成」不看资产 | 与 M5 合并做 | coverage 能报「证据齐全路径数」 |

### 4.4 一条纪律

**任何 F bundle 在跨 run 合并后，必须重提取一遍再交付**。旧 bundle 的 `feature_version` 是
`f1.2.0`，但资产已经不是同一批；`feature_version` 不编码资产版本，所以只能靠重提取保证一致。

---

## 5　M 线（`rph_ml/`，即架构规范里的 RPH-M）

### 5.1 已经做完的

- 真实工作簿导入：50 行、合并单元格展开、`row_003`–`row_052` 行号主键、`structure_candidates.v1` 投影给 P。
- 标签台账：`point/upper_bound/two_step_total/non_reported/not_determined/missing` 分类；
  `0.41 → 41%` 只转一次；`dr` 解析成 `dr_kind/dr_value`。
- 折：外层按 `group_id`（规范化底物组合哈希，`A.B ≡ B.A`）冻结、5 折、`fold_fingerprint` 落盘；
  同实验同折在结构上成立（同实验各行底物相同），但没有实验级生产守卫。
- 模型：B0/B1/B2/B3 + 嵌套 OOF（内层 CV 在 train 内）+ 百分点 MAE + 底物宏平均 + 逐组残差。
- 身份桥 `rph_ml/bridge.py`：按 `identity_hash → canonical SMILES` 重算台账身份；歧义只报不猜。
- 微小样本显式降级：`--min-trainable`，低于阈值给 `degenerate` 而不是伪装成 OOF。
- 选择性：`ln(A/B)`、界、原文顺序翻转；`SEL_B0` 留一。

### 5.2 待办

| ID | 任务 | 为什么 | 改哪里 | 验收 |
|---|---|---|---|---|
| **M1** | **覆盖率门禁 + `not_estimable`** | B2≡B0 却报 `status=ok`，会被读成「本征特征无增益」；`evaluate` 的退化分支还丢字段；M 只读 parquet，看不到 `features.v1.json` 的 `synthetic_assets` | `baselines.py::fit_core/_fit_degenerate`、`api.py::evaluate`、`features.py::resolve_feature_tables`：本征有值观测占比低于阈值（建议 50%）或组数 < 5 时，B2/B3 标 `not_estimable` + `reason`；`evaluation.v1.json` 增 `intrinsic_coverage`；features 是目录时同时读 `features.v1.json`，`synthetic_assets>0` 拒绝训练 | 用「1/50 行有值」的 ledger 断言不再出 `ok`；退化分支仍写出 `n_observations`/`fold_fingerprint`/`restricted_labels`；synthetic bundle 被拒绝 |
| **M2** | **多组分底物的身份** | 桥对 rows 027–031、036 的 12 个 species 全部 `unmatched`：工作簿 `substrate_id` 是整串（点号组分），P 的 species 是拆开的单组分 | `bridge.py`：增加「组分集合身份」——点号拆分后 canonical SMILES 排序哈希，与 pathway 的 reactant 集合比较；匹配记 `matched_sides=["substrate-components"]` | 027–031 的 5 组、036 的物种侧能链接（或明确报出缺哪一组分） |
| **M3** | **折的均衡口径** | 按行数均衡让最大的两个组各自独占一折（2 LOSO + 3 小折），且 7 组只有一个标签——这不是「5 折组 CV」 | `folds.py`：改为按组数均衡（或 `StratifiedGroupKFold` 语义），并在 `models.v1.json` 记录每折的 `n_groups`/`n_rows`/`n_single_label_groups` | 5 折组数接近 13/5≈2–3；报告里能读到每折结构 |
| **M4** | **全表 `evaluate` 首跑** | 现在连一份全表 `evaluation.v1.json` 都没有；消融只在 `evaluate` 里，`fit` 报告看不到 | `api.py::evaluate` + `cli.py`：跑 41 行 ledger + 任一 F bundle，产出 4 个 ablation step、selectivity、restricted_labels；可选加 `rph-t ablation` 子命令 | `evaluation.v1.json` 的 `fold_fingerprint` 与 `fit` 一致；ablation 每步 `n`/`mae` 可读 |
| **M5** | **coverage 两清单接资产** | 「机理完成」只数 `approved pathway with steps`，`evidence_available` 硬编码 `False`；真实 graph 从未喂给 coverage | `coverage.py`：接受 `--assets`，逐 step 核销 R/INT/TS/P + TS 虚频 + IRC 端点；没资产时退回现口径并标注 | 用 row_039 真实资产跑，输出 `completed_paths=1, evidence_available=true`；分母用 graph.pathways |
| **M6** | **选择性可估计性** | 2 个点标签且同属 1 个底物组，`SEL_B0` LOO MAE=1.992 没有意义；A/B 顺序写死 "A:B" | `selectivity.py`：≥2 组 / ≥3 点才 fit，否则 `descriptive_only` + `not_estimable`；`order` 从 P 的 `pathway_a/b` 读 | selectivity.v1.json 有 `status`/`reason`；dr 行按条件排序可读 |
| **M7** | **条件编码去重** | E1 两套编码同时进 B1（`engine_condition_matrix` 15 列 + importer 的 `e1::` 24 列），41 行配 ~39 列条件特征，哈希桶碰撞 | `features.py::engine_condition_matrix` / `observations.py`：只保留一套（建议 importer 的显式列 + 稀疏 token） | B1 列数降到 ~15；41 行 / 39 列的病态比例消失 |
| **M8** | 交付复现包 | 计划 §8 M3 要求「空输出目录重建 T 结果」 | `scripts/v5/`：一条 `make_tables.sh` 串 import→link→fit→evaluate→coverage | 新目录跑一遍，`observations/oof/models/coverage` 可复现（除时间戳） |

### 5.3 M 的硬件现实

- 41 条可训练观测 / 13 组 / 12 个文献：这是**族内评估**，不是泛化评估。任何「本征特征有效」的结论只能写成
  「在本族 7 个可联通底物上、同折比较」。覆盖率必须和指标一起报（标签覆盖 41/50 = 0.82）。
- 折已经按 `group_id` 冻结；**不要为了凑样本改折**，否则之前的数字全部作废。M3 改均衡口径时要重新冻结一版
  并把旧 `fold_fingerprint` 标成历史。
- `group_id` 现在是「规范化底物组合哈希」（`A.B ≡ B.A`），**不是**计划要求的「核准活性底物身份」。
  M2 做完之前，同一活性物种的不同前体行会被分到不同组——这会让 CV 看起来比真实更容易。

---

## 6　依赖与排期

```text
D1 协议口径 ──────────────┐
                          ├─→ C3 去重 → 全表批 → F 重提取 → M1/M5 重跑 → 交付
D2 P 的 A/B 路径 ─→ F5 ──┘
D3 L1 锚点 ───────────────┘
```

### Wave 1（今天起，1–2 天）——把「现在这一批」跑干净

1. ~~决定 D1~~ **已定：现行组合即标准机理**；契约 §3.2 同步改表；
2. ~~合并 C2~~ **已合并**（`bd9f21e` + `9b13d84`，281 passed / 1 xfailed）；
3. **F0：把 F3 的几何来源改成 `opt.xyz`**（一行排序的事，但影响整列语义）；
4. 汇总 batch2 失败表（§3.3），TS / 嵌入 / IRC 三类分别归因；
5. row_006 用新代码重跑 L4（C2e）；batch2 剩余行继续；
6. 对每行重跑 `rph-f extract`（用当前资产，不再用旧 bundle）。

### Wave 2（3–5 天）——去重与全表

6. C3 化学身份去重 + C4 批量编排入库；
7. 11 条化学边一次规划、一次跑完 L4/L3/L2；
8. F1 守卫 + F2 语义 + F3 bridge 维度；
9. M2 多组分身份 + M1 门禁 + M3 折口径 + M4 全表 evaluate。

### Wave 3（1 周）——锚点与签收

10. C5 L1 锚点（3 个）+ 实测墙钟；
11. D2 落地后做 F5 → M6 选择性；
12. M5 coverage 接资产、M7 条件编码、M8 复现包；
13. 按计划 §1 的两张清单签收：来源覆盖 50/50；机理完成 = 证据齐全路径 / 拟研究路径。

---

## 7　成本模型（基于 row_039 实测墙钟，10 核/行）

| 等级 | 单边墙钟（40+ 原子） | 主要来源 |
|---|---|---|
| L4 | 1.16 h | CREST 2690 s + 1421 s，两个 SP 各 ~25 s |
| L3 | 0.06 h | XTB2 OptTS 38 s + NumFreq（复用）0 s + 3 个 SP ~110 s |
| L2（契约 r²SCAN-3c） | **4.02 h** | `ts_opt` 5712 s（1.6 h）、IRC 4471 s（1.2 h）、两个 Freq 各 ~1 h |
| L2f（现状 B97-3c） | 估 ~1.5 h | 方法更便宜，未单独标定 |
| L1 | 未实测 | 按 S4 类比估 3–5 h/边 |

实测两行（`recompute_20261203`，10 核，L4+L3+L2）：row_039 **5 h 12 min**、row_051 **8 h 55 min**
（row_051 柔性大，CREST 2206 个构象）。按 11 条化学边估：**58–98 h 串行**；40 核 4 行并行 ≈ **15–25 h
理想 + 20–30% 重试**。若按现状「28 条路径不去重」跑，成本再乘 ~2.5（28/11）——这就是 C3 的算力价值。
另外注意：`ts_seed_fallback_frames=2` 意味着失败的种子最多再付 2 次 OptTS（每次数小时），批预算要留余量。

---

## 8　验收命令

```bash
# 0) 基线
.venv/bin/python -m pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py \
  tests/test_v5_planning.py tests/test_v5_features.py tests/test_v5_ml.py \
  tests/test_v5_m0_integration.py tests/test_v5_recompute_robustness.py \
  tests/test_v5_geometry_embedding.py tests/test_v5_bimolecular_geometry.py \
  tests/test_v5_ts_seed_fallback.py
# -> 227 passed, 1 xfailed

# 1) 全表去重（C3 前后各跑一次）
.venv/bin/python - <<'PY'
import json
from collections import Counter
from rph_core.v5.planning.api import plan_jobs, load_profile
g = json.load(open(".v5_local/wb_run/graph/reaction_graph.v1.json"))
obs = plan_jobs(g, load_profile("L2"))
print("obligations", len(obs), "unique_job_keys", len({o["job_key"] for o in obs}))
print(Counter(o["job_type"] for o in obs))
PY

# 2) 化学边数量
.venv/bin/python - <<'PY'
import json
from collections import defaultdict
g = json.load(open(".v5_local/wb_run/graph/reaction_graph.v1.json"))
sp = {s["species_id"]: s for s in g["species"]}
groups = defaultdict(list)
for st in g["steps"]:
    key = (tuple(sorted(sp[r]["identity_hash"] for r in st["reactants"])),
           tuple(sorted(sp[p]["identity_hash"] for p in st["products"])))
    groups[key].append(st["pathway_id"])
print("pathways", len(g["steps"]), "chemistries", len(groups))
PY
# -> pathways 28 chemistries 11

# 3) F 重提取（真实资产，QC 调用必须为 0）
.venv/bin/python bin/rph-f extract --graph .v5_local/row039/graph/reaction_graph.v1.json \
  --assets .v5_local/row039/runs/L4/qc_asset.v1.json \
  --assets .v5_local/row039/runs/L2/qc_asset.v1.json \
  --assets .v5_local/row039/runs/L1/qc_asset.v1.json --out /tmp/f_check --json
# -> features_total 41, ok 37, missing 4, qc_calls 0

# 4) 身份桥覆盖率
.venv/bin/python bin/rph-t link --graph .v5_local/wb_run/graph/reaction_graph.v1.json \
  --observations .v5_local/wb_run/t/observations.parquet --out /tmp/link --json
# -> 118 entities: 106 linked, 12 unmatched, 28 observation ids

# 5) 批进度
.venv/bin/python .v5_local/batch2_20261204/status_batch.py
```

---

## 9　风险登记

| 风险 | 影响 | 触发条件 | 对策 |
|---|---|---|---|
| 协议口径未定就铺全表 | 交付的 ΔE‡ 方法不可追溯 | 直接跑 L2f 并写进论文/报告 | D1 先定，coverage 写 profile |
| 不去重直接规划 28 条 | 3.4× 算力、14 倍重复产物 | 有人写 `for row in 50: plan` | C3 + 批量脚本按化学组调度 |
| P 不出 A/B | F4、选择性、`#24–28` 全部不可交付 | M1 里程碑 | 把 D2 作为 P 的显式交付项 |
| 旧 F bundle 被继续使用 | 训练集混入 CPCM/旧 run 数据 | 直接拿 `f_merged` 去 fit | F1 守卫 + 一律重提取 |
| F3 几何取种子帧 | 「TS 异步性」恒 0，把同步协同写死进训练集 | 直接重提取（status 全 ok，看不出来） | F0：优先 `opt_xyz`；回归断言 0.324 |
| F2 的 span/mean ≈ `--ewin` | 把采样强度当化学信号 | 不同 `--ewin` 的两批资产混在一起 | F4：标协议描述符或改用 DFT 相对能 |
| 租约 900 s < ts_opt 数小时 | 并行/重启时被抢锁 | 两进程同目录 | C8：心跳或 `lease_seconds > timeout` |
| 选择性只有 4 条 | 任何选择性数字都不可估计 | 有人报 SEL 指标 | M6 门禁，只报「不可估计」 |
| P 改 `review_status` 触发整批重算 | 算力白烧、资产 id 全变 | P 把 pending 路径批量置 approved | C16：哈希剔除嵌套 review 字段 |
| `review_status!=approved` 静默只跑参考作业 | 以为跑了机理，其实只有 4 个 SP | 图里有未批准路径 | C15：返回 incomplete + 非 0 |

---

## 附录 A　本轮实测数据点（可复核）

- `227 passed, 1 xfailed in 52.11s`（10 个 V5 测试文件）
- 全表图：28 pathway / 62 species / 28 steps；`review.unresolved=22`（19 化学计量 + 3 模板）
- 化学去重：28 → **11**；rows 013–026 = 1 条，rows 027–031 = 1 条
- `plan_jobs` 全表：L4 112 义务 / 112 唯一键（理想 42）；L2 416 / 416（理想 124）
- row_039 墙钟：L4 4160.7 s、L3 203 s、L2 14476.9 s（契约 r²SCAN-3c）
- F 重提取（row_039 当前资产）：41 行 / 37 ok / 4 missing / `qc_calls=0`
- F3 几何来源（独立复核）：`input.xyz` 2.275/2.275 → 异步性 4.48e-7；`opt.xyz` 2.329/2.0048 → **0.324**
- 身份桥：118 实体 / 106 linked / 12 unmatched / 28 observation
- M 指标：B0 18.11、B1 21.37、B2 18.11、B3 23.34 pp；41 可训练 / 13 组 / 5 折
- 选择性：4 条 dr、2 点 2 界、`SEL_B0` n=2
- batch2：9 行；row_013 L3 `ts_opt` 2 次失败（未收敛）；row_006 L4 product 嵌入失败（conformer_search + SP）
