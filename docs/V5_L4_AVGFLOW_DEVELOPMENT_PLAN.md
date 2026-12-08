# V5-L4 AvgFlow 开发计划（双任务版）

- 版本：v1.3（2026-12-08）
- 变更：按三路审核收敛（契约 / 计划 / 科学）；口径以 `.ds_scratch/review/CONVERGENCE_DECISIONS.md`（下称「裁定表」）为准。v1.1 的「GPU 生成 / CPU 计算」双 job 拆分保留；engine 语义、`retention_rule`、立体化学闭环、缓存/重算边界与验收门槛按裁定表 D1–D14 改写。
- **2026-12-08 口径变更**：GPU job 改为“生成到 **256 个合法构象**为止”（raw 上限 16384），stereo gate 前移到 GPU；`accepted.xyz` 作为 CPU 输入，CPU 只保留 post-opt 复检。`min_accepted` 从 128 改为 256；`yield_tier` 相应为 `<256 failed / 256–511 low_yield / >=512 normal`。设计细节见 `V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` §0.5.6。
- 范围：V5 stage 1 的 L4；AvgFlow 64M 替换 CREST；6 kcal 电子候选 + 只保留有自由能的最终系综。
- 对应设计：[`V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`](V5_L4_AVGFLOW_WORKFLOW_DESIGN.md)
- 不改：V4 S0–S4；F2 的文件名与能量注释格式。F2 仍以 `conformer_search` 的 `conformers.xyz` 为 L4 系综来源（默认 job types 也含 `geometry_opt`，但 L4 系综只来自 `conformer_search`）；F2 只按裁定表 D5 / 本计划 D18 增加 provenance 字段，不改能量语义。

> 口径说明：本计划的 job / engine / 目录 / 资产 / 门槛全部以裁定表为准；裁定表没有覆盖的，保留 v1.1 原文。

---

## 1　目标与非目标

### 1.1 目标

1. **生成与计算分属两个 job**：
   - `conformer_generate`（GPU）：跑 AvgFlow 并做 stereo gate；每轮后过滤，合法帧不足 256 就继续加轮（raw 上限 16384），达到即停；不调用 xTB/ORCA；
   - `conformer_search`（CPU）：直接读取 GPU 的 `accepted.xyz`，跑 GFN2 opt、opt 后立体复检、去重、6 kcal、HF-3c + mRRHO，输出最终自由能系综。
2. 两个 job 可以分别提交到 GPU 节点和 CPU 节点，**GPU 分配不覆盖任何 CPU 计算**。
3. 两个 job 都可独立 resume / recompute：
   - GPU 重算只影响 raw/accepted；
   - CPU 重算复用 accepted；
   - thermo 重算复用 6 kcal 候选。
4. 运行期零 CREST；F2 仍只读 `conformer_search` 资产。
5. 最终 `conformers.xyz` 只含自由能的帧（默认 top100，命中不足自动 escalated），按 G 升序；**每一帧都通过目标立体判定**。
6. **同一 `--out` 串行执行**：GPU job 全部完成后才启动 CPU job（裁定表 D7；本计划 D15），避免 F2 看到两份系综。

### 1.2 非目标

- 不改 V4 S0–S4。
- 不新增 `job_type` 给 F2；`conformer_generate` 是新的上游 job，F2 不读。
- 不做 AvgFlow 微调/重训。
- 不把权重或 scratch 产物提交进公开仓库。
- 不在一个 job 内同时申请 GPU 和 CPU 大块资源。
- 不在本期升级全局 `feature_version`；ML rebaseline / retrain 单列为 Phase 6 任务（裁定表 D5）。

---

## 2　已冻结的决策

> 编号说明：本表是计划的本地编号（v1.1 起沿用），与裁定表的 D1–D14 **不是同一套**；两套编号不通用，冲突时以裁定表内容为准。主要对应：计划 D3 ↔ 裁定 D3/D4；计划 D8/D9 ↔ 裁定 D8/D10；计划 D11/D12 ↔ 裁定 D1/D7；计划 D13 ↔ 裁定 D6/D13；计划 D15–D19 ↔ 裁定 D7、D6、D4、D5、D8。

| 编号 | 决策 |
|---|---|
| D1 | 纯 AvgFlow，无 CREST 回退 |
| D2 | GPU 每 species 补到 **256 个合法构象**；raw 上限 16384（2026-12-08 取代固定 4096） |
| D3 | 6.0 kcal 电子候选窗（内部，**先量后定**：pilot 用 13 物种现有 10 kcal CREST 系综量最低 hit 的电子能，任一 hit 超过 6 kcal 就保留 10；`row_039` 的 5.53 kcal 是边界案例）；`retention_rule=free_energy_only`；dedup RMSD<0.5 Å |
| D4 | 热化学默认 `top100`；`all` 可选（cap 1000）；top100 命中不足自动 escalated（见本计划 D17） |
| D5 | 只保留有自由能的帧：`conformers.xyz` = 成功 G 帧，按 G 升序；best=G-min；`candidates.xyz` 只作内部候选，**不写进** `evidence.conformer_source` |
| D6 | 立体过滤在 GFN2 opt 之前；排除 N；镜像救援（镜像坐标必须写死，见本计划 D19） |
| D7 | 原子序：`mapped_smiles` + 自研 launcher，零回映 |
| D8 | **质量分级正交化**：`yield_tier` = `normal`（accepted ≥512）/ `low_yield`（256–511）/ `failed`（<256）；`thermo_status` = `complete` / `incomplete`（defer 后只留成功 G 帧）；两个维度分开写，不再用复合 `quality_tier` |
| D9 | thermo 失败 `defer`：只留成功 G 帧，`thermo_status=incomplete`；不删可用旧资产 |
| D10 | 外部 QC 走 `qc_jobs`；AvgFlow 走 `utils/avgflow_interface.py` 子进程边界 |
| **D11** | **拆成两个 job：`conformer_generate`（GPU）→ `conformer_search`（CPU）→ `single_point`；`LEVEL_REQUIRED_JOB_TYPES["L4"]` 仍是 `("conformer_search", "single_point")`，`minimum_jobs` 改为 `("conformer_generate", "conformer_search")`** |
| **D12** | **obligation 带 `resource_class: gpu\|cpu`；`rph-c run --class gpu\|cpu` 只跑对应子集** |
| **D13** | **`recompute_epoch` 存 `job_state.meta`；`--recompute` 必须触发 replan；raw hash 不写进 job_key，执行时校验；supersede 只在新 attempt 成功后才生效（失败保留旧 done）** |
| **D14** | **只处理 natoms < 100 的体系**；`max_atoms_exclusive: 100`；避开 AvgFlow `data_utils.py:163,178` 的 ARPACK 分支；成本按 68 原子实测，99 原子估 1.5–2× |
| **D15** | **同一 `--out` 串行执行**：GPU job 全部完成后才启动 CPU job；同一时刻只允许一个 `run_pending` 进程 |
| **D16** | **L4 AvgFlow 推荐 fresh `--out`**；复用目录时由 `run_pending` 自动 supersede 旧 `done`（同 species/job_type/job_spec 只留一份；不同 profile 的旧 done 也退休并写 `evidence.superseded_by`），本次失败则保留旧 done |
| **D17** | **top100 + hit-count guard**：top100 中命中目标几何规则的构象数 `n_hit < 5` → 该物种自动 escalated 到 `all`（cap 1000），evidence 记 `thermo_scope_actual` |
| **D18** | **`energy_basis` / `yield_tier` / `thermo_scope_actual` 透传到 F2 provenance 与 T observations**；ML rebaseline / retrain 单列（Phase 6），不塞进 pilot |
| **D19** | **opt 后无条件立体复检**（不匹配帧丢弃、记 `post_opt_rejected`；pass<0.99 警告、<0.95 failed）+ **镜像坐标写死**（`x→−x` 后写进 `accepted.xyz` 并记 hash）+ **最终 100% 目标立体断言** |

---

## 3　架构与模块边界

```text
┌──────────────────────── GPU 节点（先跑完）────────────────────────┐
│ rph-c run --graph <graph> --obligations <out>/obligations.json       │
│           --out <out> --class gpu --real                             │
│   obligation: conformer_generate (engine=avgflow)                    │
│   rph_core/v5/planning/conformer/generate.py                          │
│     preflight GPU → AvgFlow 自适应补到 256 合法帧（raw 上限 16384）  │
│     → raw.xyz + generation_manifest.json + avgflow.log                │
│     → qc_asset(conformer_generate, status=done, energy=None)          │
│   资源：1 GPU + 少量 CPU；不跑 xTB/ORCA                               │
└───────────────────────┬──────────────────────────────────────────────┘
                        │ 同一 out_dir / ledger（NFS）
                        │ 串行硬规则：GPU 全部 done 后才启 CPU
┌───────────────────────▼────────────────────────── CPU 节点 ─────────┐
│ rph-c run ... --class cpu --real                                      │
│   obligation: conformer_search (engine=xtb)                           │
│   硬前置(depends_on): conformer_generate 的 raw.xyz + hash（从 qc_asset 解析）│
│   rph_core/v5/planning/conformer/refine.py                            │
│     stereo filter → GFN2 opt → post-opt 立体复检 → dedup → 6 kcal     │
│     → thermo (HF-3c + mRRHO, top100 + hit guard)                      │
│     → conformers.xyz（只含 G 帧，100% 目标立体）→ best → evidence     │
│   资源：20 CPU cores；不申请 GPU                                      │
└──────────────────────────────────────────────────────────────────────┘
```

### 3.1 新增/修改文件

| 文件 | 动作 | 职责 |
|---|---|---|
| `scripts/v5/avgflow_generate.py` | 新增 | avgflow venv 内运行；load ckpt once、批量 species、写 raw + manifest |
| `rph_core/utils/avgflow_interface.py` | 新增 | 主环境 subprocess 边界；preflight、请求、manifest、exit codes |
| `rph_core/utils/stereo_filter.py` | 新增 | 目标立体集合、逐帧判定（raw 与 opt 后同一套）、镜像坐标救援与 hash |
| `rph_core/utils/conformer_ensemble.py` | 新增 | 6 kcal 窗、对称 RMSD dedup、排序、XYZ/energies |
| `rph_core/utils/thermo_ensemble.py` | 新增 | top100/all 池、hit-count guard、HF-3c/mRRHO 编排、G/布居、`thermo.json` |
| `rph_core/utils/qc_jobs.py` | 修改 | 新增 `run_conformer_search`（L4 CPU 编排入口）与 `run_xtb_ensemble`（opt/sp 批量）；HF-3c SP 批量 fan-out 在 P3-1 落（`run_single_point` 保持 ORCA-only） |
| `rph_core/utils/xtb_runner.py` | 修改 | 补 `--sp` 原语；每帧独立 work_dir（现有 `optimize`/`hessian` 共用 `self.work_dir`） |
| `rph_core/v5/planning/conformer/generate.py` | 新增 | GPU job：preflight + AvgFlow + 资产 |
| `rph_core/v5/planning/conformer/refine.py` | 新增 | CPU job：stereo→GFN2→post-opt→dedup→6 kcal→thermo→best |
| `rph_core/v5/planning/executor.py` | 修改 | 两个 job 的分派；`engine_version` 读 obligation；依赖资产解析（raw + raw_sha256 校验）；evidence |
| `rph_core/v5/planning/profiles.py` | 修改 | L4 计划三条 obligation；**`expected_evidence["conformer_search"]["retention_rule"]` 改 `free_energy_only`**；`_JOB_SPEC_FIELDS` 加 `parameters` |
| `rph_core/v5/planning/obligations.py` | 修改 | `_JOB_SPEC_CACHE_FIELDS` 加 `parameters`；obligation 加 `resource_class`；CPU key 含上游 job_key（epoch 由 scope 派生） |
| `rph_core/v5/planning/runner.py` / `cli.py` | 修改 | `--class gpu\|cpu` 过滤；`plan --recompute`（epoch 按 scope 存 ledger，重 plan）；依赖缺失/文件缺失标 `waiting_dependency`；旧 done 资产自动 supersede |
| `rph_core/v5/planning/store.py` | 修改 | `recompute_epoch` 落 `job_state.meta`；`mark_superseded`；NFS 下 `journal_mode=DELETE`（可配） |
| `rph_core/v5/contracts.py` | 修改 | `JOB_TYPES` 加 `conformer_generate`；L4 描述；**不新增 `waiting_dependency` 状态**（它只进 run summary/ledger，不进 asset STATUSES） |
| `config/defaults.yaml` | 修改 | 两个 job spec；**资源增量**（不新增无人消费的键）；`engine_versions.avgflow`；`retention_rule`；`hit_count_guard`；profile id |
| `tests/test_v5_planning.py` | 修改 | L4 三条 obligation/顺序/计数；`expected_evidence`；dry-run 假阳性（新 job `status=skipped`） |
| `tests/test_v5_stereo_postopt.py` | 新增 | 镜像帧 → 最终 best 是目标构型；opt 后翻转帧被丢弃 |
| `tests/test_v5_asset_merge.py` | 新增 | 同 species 两份 `conformer_search` done 资产不被 F2 合并；supersede 只在新 attempt 成功后 |
| `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md` | 修改 | job_type 枚举、L4 展开（三条 obligation）、L4 理论表（AvgFlow / xtb / HF-3c） |
| `AGENTS.md` | 修改 | V5 段补 `conformer_generate` 与双 job 口径、新增测试清单（V4 段不动） |
| `.github/workflows/ci.yml` | 修改 | V5 测试 step（mock only，见 §8.4） |
| `tests/test_v5_*.py` | 新增/修改 | 见 §8 |

### 3.2 两个 job 的契约

#### 引擎语义（裁定表 D2，唯一口径）

| job | engine | `engine_version` 来源 | evidence 里补什么 |
|---|---|---|---|
| `conformer_generate` | `avgflow` | `v5.engine_versions.avgflow` | `generator` 块（模型、ckpt sha、seed、rounds） |
| `conformer_search` | `xtb` | `v5.engine_versions.xtb` | `generator`（继承上游 provenance）+ `thermochemistry`（HF-3c/mRRHO） |
| `single_point` | `orca` | `v5.engine_versions.orca` | 不变 |

- CPU asset 写 `engine="xtb"`、`engine_actual="xtb+orca"`（HF-3c 在本 job 内做，逐方法记在 `thermochemistry`）；GPU asset 写 `engine="avgflow"`、`engine_actual="avgflow 64M"`。
- `build_real_asset` 的 `engine_version` 改为读 `obligation.get("engine_version")`，不再用 `outcome.orca_version or "6.1.1"`。

#### Job A：`conformer_generate`（GPU）

- 输入：`mapped_smiles`、`target_accepted=256`、`max_raw_conformers=16384`、`round_raw_size=2048`、`job_seed`、`np_seed`、checkpoint sha、`n_steps`、`batch`。
- 输出（`<out>/work/jobs/<gpu_ob_id>/`）：
  - `raw.xyz`：全部已生成帧（<=16384），`AddHs(mapped)` 原子序；
  - `accepted.xyz`：仅通过目标 stereo 的帧，镜像救援后的坐标；
  - `stereo.jsonl`：GPU raw gate 的逐帧判决；
  - `generation_manifest.json`：`symbols` + hash、ckpt sha、seed、rounds、`n_frames`、`n_accepted`、`target_accepted`、`max_raw_conformers`、`stereo_filtered`、`accepted_sha256`、`complete`；
  - `decision.json`：`stopped_reason=target_accepted|max_raw_cap`；
  - `avgflow.log`。
- 资产：`job_type="conformer_generate"`、`status=done`、`energy=None`、`engine="avgflow"`；
  - `files` 含 `raw_xyz`、`accepted_xyz`、`stereo_jsonl`、`generation_manifest`、`log`，各带 `sha256`；
  - `evidence.generator` 含 model、`checkpoint_sha256`、`job_seed`/`np_random_seed`、`n_seeds_raw`（实际 raw 帧数）、`target_accepted`、`n_accepted`、`stereo`、`rounds`、`complete`；
  - **不写** `conformer_ensemble`，不写能量。
- 资源：`resource_class="gpu"`；1 GPU；不跑任何 xTB/ORCA。
- 失败：exit 10/11/12/13 → `failed`；`exit 14` / `accepted<256` → `failed`（`low_stereo_yield`），不生成 done 资产。
- dry-run（裁定表 D12）：`status="skipped"`、`evidence={"not_executed": true}`、`files=[]`、`energy=None`；不得生成假 done 资产，dry-run 资产在 F2/F3 不可消费。

#### Job B：`conformer_search`（CPU）

- 硬前置：`depends_on` 指向同 species/role 的 `conformer_generate` done 资产。执行时**优先从 `qc_asset.v1.json` 解析上游 `accepted.xyz` 与 `accepted_sha256`**；只有旧资产没有 accepted 时才回退 `raw.xyz` + CPU raw gate。上游 `n_accepted<256` 或 accepted 文件缺失/哈希不符 → failed。
  - 上游未 done → `waiting_dependency`（不失败、不占 lease）；
  - 上游 done 但文件缺失/哈希不符 → failed（`missing_raw_ensemble` / `raw_hash_mismatch`）；
  - **禁止** `_input_for` 在缺依赖时静默回落到 RDKit 嵌入几何。
- 输入：upstream `raw.xyz` + manifest；stereo/opt/dedup/thermo 参数。
- 输出（`<out>/work/jobs/<cpu_ob_id>/`）：
  - preflight 结果记入 `qc_asset` evidence 的 `generator.preflight`；`generation_manifest.json` 由 launcher 写模型/种子/轮次；
  - `accepted.xyz`（立体过滤后；镜像帧写**镜像后坐标**）；
  - `candidates.xyz` / `candidates.energies`（6 kcal 电子候选，内部）；
  - `conformers.xyz`（**只含有 G 的帧**，按 G 升序，注释 `G_total`，100% 目标立体）；
  - `conformers.energies`（相对 G kcal）；
  - `thermo.json`（HF-3c、G_RRHO、G、布居、G_conf、`n_hit`、scope 实际值）；
  - `best_conformer.xyz`（G-min）；
  - `basins.json`；
  - `stereo.jsonl`（raw 过滤 + opt 后复检记录）、`opt/`、`refine.log`。
- 资产：`job_type="conformer_search"`（F2 读取）。
  - `engine="xtb"`、`engine_actual="xtb+orca"`；
  - `conformer_ensemble`：`energy_method="HF-3c + GFN2-xTB mRRHO"`、`energy_basis="hf3c_plus_mrrho"`、`n_conformers`=成功 G 帧数、`retention_policy="free_energy_only; window=6.0 kcal; rmsd=0.5 A; thermo_pool=top100+guard"`；
  - `evidence.conformer_source` 只列 `conformers.xyz`，**不得**列 `candidates.xyz`；
  - `stereo` 块含 `post_opt_check`/`post_opt_checked`/`post_opt_rejected`/`post_opt_pass_rate`/`mirror_coords`；`thermochemistry` 块含 `thermo_scope_requested`/`thermo_scope_actual`/`n_hit`/`n_valid`；`generator.inherited_from` 指向 GPU obligation；另含 `yield_tier`、`thermo_status`。
- 资源：`resource_class="cpu"`；20 cores；1 core/job for xTB，ORCA 1 core/job。
- 失败：accepted 缺失/哈希不符 → failed；成功 G 帧<20 → failed；accepted<256 → failed（`low_stereo_yield`）；thermo 部分失败 → 只留成功 G 帧 + `thermo_status=incomplete`。

### 3.3 依赖、缓存与重算边界

- **计划层**：L4 每个 `(species, role)` 展开为三条 obligation（新增的两条 conformer job + 原有 `single_point`），顺序固定：
  ```text
  conformer_generate (GPU) → conformer_search (CPU) → single_point (ORCA)
  ```
  `depends_on` 保留现有语义（顺序/审计，规划期校验“先前出现、非自环”），并承担硬前置：CPU job 的 `depends_on` 指向 generate；runner 检查依赖资产 `status=done` 且必需文件（`raw_xyz`/`opt_xyz`）存在，缺失即 `waiting_dependency`，不回落、不失败。**不新增 `requires` 字段**。
- **job_key**：
  - Job A 的 key 含 checkpoint sha、model、`n_steps`、`n_frames`、`mapped_smiles` hash、seed、`v5.engine_versions.avgflow`、`generate` epoch；
  - Job B 的 key 含 GPU obligation 的 key、`generate`/`search` epoch、search 参数（含 `engine_versions.xtb`）；
  - **raw hash 不写进 job_key**：执行时读 `generation_manifest.json` 校验，不一致标 stale/superseded（裁定表 D13）；
  - `resource_class` 不进 job_key（只影响调度）。
  - `v5.engine_versions` 新增 `avgflow` 会让所有 L4 job_key 变化，旧 run 不复用——预期行为。
- **`recompute_epoch`**：按类别记在 `job_state.meta`（`{"generate": n, "search": m}`），不是新列。
- **`--recompute`**：必须触发 replan（从 `obligations.json` 的 `level`/`profile_id` 重跑 `plan_jobs`，原子替换后再执行）；禁止直接读旧 `obligations.json` 跑。
- **supersede**：新 attempt **成功之后**才把旧资产标 `superseded` 并写 `evidence.superseded_by`；attempt 失败则保留旧 `done`。资产校验要求 `superseded` 指向一个 done 资产。
- **F2 单一份守卫**：同 species/level/profile 同时存在两份 done `conformer_search` 系综 → F2 fail loud（`ambiguous_conformer_ensemble`），不 merge。

---

## 4　调度、资源与重算

### 4.1 资源类与串行规则

`v5.resources` 采用**增量**改法：只保留 `profiles.py` / `runner.py` 实际读取的键，不再写 `gpu_devices` / `cpu_workers` / `xtb_ensemble_workers` / `orca_parallel_jobs` 这类无人消费的键（配置全文见 §6）。

```yaml
v5:
  resources:
    total_cores: 20
    max_workers: 1          # 串行：同一 --out 同时只允许一个 run_pending
    max_attempts: 2
    lease_seconds: 32400    # ≥ 单 job 上限（CPU ≤8 h）；或改心跳续租（裁定表 D7）
```

- Job A 资源请求：1 GPU + 4 cores（launcher 本身 CPU 很轻）。
- Job B 资源请求：20 cores、0 GPU。
- **串行硬规则**（裁定表 D7；本计划 D15）：
  - 同一 `--out` 同一时刻只允许一个 `run_pending` 进程；
  - GPU job 全部 `done` 之后才启动 CPU job；
  - 文件锁 `<out_dir>/.avgflow_gpu.lock` 保留（同节点多 GPU 时防两个生成进程）；
  - 开发机的 `--class all` 只表示**单节点顺序跑**，不是并行。
- 正确命令形式（`plan` 产出义务，`run` 只消费 `--obligations`）：

  ```bash
  # 一次，产生 obligations.json（两个节点共用同一 out）
  rph-c plan --graph reaction_graph.v1.json --level L4 --out <out>

  # GPU 节点（先跑完）
  rph-c run --graph reaction_graph.v1.json \
            --obligations <out>/obligations.json \
            --out <out> --class gpu --real --resume

  # CPU 节点（确认 GPU 全部 done 之后）
  rph-c run --graph reaction_graph.v1.json \
            --obligations <out>/obligations.json \
            --out <out> --class cpu --real --resume
  ```

- `--class` 过滤发生在 CLI/runner 层：只把匹配 `resource_class` 的 obligation 交给 `run_pending`；其余保持 pending。
- 依赖未满足（含 done 但必需文件缺失）的 CPU obligation：runner 标记 `waiting_dependency`（不失败、不占 lease），等 GPU 任务完成后再跑。

### 4.2 重算（recompute）

```bash
# 重算必须先 replan（epoch 写 ledger，按 scope 累积），再按 class 执行
rph-c plan --graph <graph> --level L4 --out <out> --recompute generate
rph-c run  --graph <graph> --obligations <out>/obligations.json --out <out> --class gpu --real

rph-c plan --graph <graph> --level L4 --out <out> --recompute search
rph-c run  --graph <graph> --obligations <out>/obligations.json --out <out> --class cpu --real

rph-c plan --graph <graph> --level L4 --out <out> --recompute thermo
rph-c run  --graph <graph> --obligations <out>/obligations.json --out <out> --class cpu --real

rph-c plan --graph <graph> --level L4 --out <out> --recompute all
rph-c run  --graph <graph> --obligations <out>/obligations.json --out <out> --class all --real
```

| 模式 | 动作 | job_key / 缓存 | 下游与 supersede |
|---|---|---|---|
| `generate` | 归档旧 `conformer_generate` 资产与 raw；`generate` epoch +1；触发 replan；重跑 GPU | GPU key 变，CPU key 随之变 | 新 GPU 成功后旧 GPU 资产 `superseded`；CPU 等新 raw 成功后重跑，旧 CPU 资产此时才 `superseded`；失败保留旧 done |
| `search` | 复用 raw 重跑 CPU；`search` epoch +1；触发 replan | CPU key 变；GPU 不动 | 新 CPU 成功后才 supersede 旧 CPU 资产 |
| `thermo` | 复用 `candidates.xyz` 只重跑 stage 4b，在同一 job 目录内原子替换 `thermo.json`/`conformers.*`/`best` 并更新同一资产的 files/hash | key 不变（stage 级 bypass） | 不产生第二份资产 |
| `all` | `generate` + `search` 都重算 | 全链路 key 变 | 同 `generate` |

实现要点：
- `--recompute` 必须触发 replan，不允许直接复用旧 `obligations.json`。
- 归档复用 `utils/superseded_archive.py` 的语义；不删除可用旧资产。
- **先成功、后 supersede**：新 attempt 成功前旧资产保持 `done`；重算窗口内 F2 不得读该 `out_dir`（`run_manifest` 记 `recompute_in_progress`）。
- `--resume` 默认复用 done；`--recompute` 显式强制。

### 4.3　断点与续算矩阵

路径口径：GPU 产物在 `<out>/work/jobs/<gpu_ob_id>/`，CPU 产物在 `<out>/work/jobs/<cpu_ob_id>/`（设计 §4.1 按同一布局同步）。

| 中断位置 | 已落盘检查点 | 重启行为（`--resume`） | 强制重算 |
|---|---|---|---|
| GPU 第 r 轮生成 | `<gpu>/round_<r>/raw.xyz` + `<gpu>/round_<r>/manifest.json` | 已完成轮复用，只补缺失轮；合并 `raw.xyz`、`generation_manifest.json` 最后写，作为完成提交点 | `--recompute generate` |
| GPU 全部完成 | `<gpu>/raw.xyz` + `generation_manifest.json` | 校验 manifest/raw hash 后跳过整个 GPU job | `--recompute generate` |
| stereo filter | `<cpu>/accepted.xyz` + `<cpu>/stereo.jsonl` + 摘要 | 跳过；只对缺失帧重跑 | `--recompute search` |
| GFN2 opt | `<cpu>/opt/<conf_id>/xtbopt.xyz` + `<cpu>/energies.jsonl` | 逐构象跳过已完成项；失败项重试 1 次 | `--recompute search` |
| opt 后立体复检 | `<cpu>/stereo.jsonl` 的 `post_opt_*` 记录 + 已优化构象 | 跳过已复检帧；pass<0.99 警告、<0.95 failed | `--recompute search` |
| 6 kcal + dedup | `<cpu>/basins.json` + `<cpu>/candidates.*` | 跳过；直接进 thermo | `--recompute search` |
| HF-3c SP | `<cpu>/thermo/<conf_id>/hf3c.out` | 逐构象跳过 | `--recompute thermo` |
| xTB mRRHO | `<cpu>/thermo/<conf_id>/xtb_enso.json` | 逐构象跳过；失败/虚频项重试或排除 | `--recompute thermo` |
| hit-count guard | `<cpu>/thermo.json` 的 `n_hit`/`thermo_scope_actual` | 已算则跳过；缺失则从逐构象结果重建 | `--recompute thermo` |
| 最终 `thermo.json` | 原子写，最后提交 | 已完成则跳过；缺失则从逐构象结果重建 | `--recompute thermo` |
| 最终资产 | `qc_asset` done | `run_pending` 的 idempotency 直接复用 | `--recompute all/search` |

**硬规则**：
- 所有中间文件先写 `.tmp` 再 `os.replace`；`manifest.json`/`thermo.json` 最后写，作为阶段完成提交点。
- 断点续算只复用“文件 + hash/方法栈都匹配”的结果；不匹配就当缺失，不猜。
- `accepted.xyz` 属于 **CPU job 目录**，不得写进 GPU round 目录。
- `run_pending` 的 `resume` 只解决 obligation 级复用；AvgFlow 内部的逐轮/逐构象续算必须在 P1/P2 显式实现，不能只靠外层重试。

### 4.4　共享文件系统与 ledger

- 两个任务必须指向同一个 `--out`（NFS/共享盘），并遵守 §4.1 的串行硬规则。
- **NFS 下的 SQLite**：`store.connect` 现在用的 WAL 在 NFS 上不安全——改为 `journal_mode=DELETE`（可配），或把 ledger 放到本地盘、`--out` 仍共享。
- **lease**：`lease_seconds` 必须 ≥ 单 job 上限（`32400`），或实现心跳续租；lease 过期后重新 acquire，不做双写。
- 资产写入：串行模式下 `_flush_assets` 仍安全；若将来并行，必须改成写前重读 + merge 或分区写。
- 非共享盘：本阶段不支持内建 sync step（开放问题 1 已关闭），作为部署约束写进 runbook。

---

## 5　数据契约

### 5.1 GPU job 产物

```text
<out>/work/jobs/<gpu_ob_id>/
├── round_<r>/raw.xyz / round_<r>/manifest.json   # 续算检查点
├── raw.xyz                                        # 全部已生成帧（<=16384）
├── accepted.xyz                                   # GPU stereo gate 的合法帧
├── generation_manifest.json                       # 完成提交点
├── decision.json                                  # 自适应轮次摘要
└── avgflow.log
```

### 5.2 CPU job 产物

```text
<out>/work/jobs/<cpu_ob_id>/
├── accepted.xyz                         # 由上游 GPU accepted.xyz 复制；镜像坐标已落盘
├── stereo.jsonl                         # raw 过滤 + opt 后复检记录
├── opt/<conf_id>/xtbopt.xyz
├── energies.jsonl
├── basins.json                          # 去重后的盆地
├── candidates.xyz / candidates.energies     # 6 kcal 电子候选（内部）
├── thermo/<conf_id>/hf3c.out + xtb_enso.json
├── thermo.json
├── conformers.xyz / conformers.energies     # 只含有 G 的帧
├── best_conformer.xyz
└── refine.log
```

CPU job 不复制 `raw.xyz`；执行时从上游 `qc_asset` 解析路径 + hash。

### 5.3 `thermo.json`

```json
{
  "schema_version": "l4_thermo.v1",
  "thermo_scope_requested": "top100",
  "thermo_scope_actual": "top100",
  "n_hit": 11,
  "n_valid": 98,
  "temperature_k": 298.15,
  "electronic_method": "HF-3c",
  "thermo_method": "GFN2-xTB SPH+mRRHO",
  "ranking_formula": "E_HF3c + G_RRHO",
  "n_pool": 100, "n_hf3c_ok": 100, "n_mrrho_ok": 98, "n_rejected": 2,
  "status": "incomplete",
  "best_thermo": "conf_0001", "best_electronic": "conf_0001",
  "conformers": [
    {"conf_id": "conf_0001", "e_hf3c_hartree": -1527.61094768,
     "g_rrho_hartree": 0.50999344, "g_total_hartree": -1527.10095424,
     "relative_g_kcal": 0.0, "boltzmann_population": 0.137,
     "n_imag": 0, "status": "ok"}
  ],
  "ensemble": {"z_rel": 7.31, "g_conf_kcal": -1.18, "population_sum": 1.0}
}
```

- `thermo_scope_requested` 恒为 `top100`（默认）或 `all`（显式配置）；`thermo_scope_actual` ∈ `top100|all_escalated`；`scope` 旧字段由这两个字段取代。
- `n_hit` = 池中命中目标几何规则的构象数；`n_valid` = 成功算出 G 的帧数。`n_hit < 5` 时该物种必须 `all_escalated`。
- `status=incomplete` 表示 defer 后剔除了失败项（本例 98 帧），**只保留成功 G 帧，不回退电子系综**；`status=complete` 表示池内全部算出 G。

### 5.4 资产

- GPU asset：`job_type="conformer_generate"`；`engine="avgflow"`、`energy=None`；F2 不读。
- CPU asset：`job_type="conformer_search"`；`engine="xtb"`、`engine_actual="xtb+orca"`；
  - `conformer_ensemble.energy_method="HF-3c + GFN2-xTB mRRHO"`、`energy_basis="hf3c_plus_mrrho"`、`n_conformers`=成功 G 帧数；
  - `yield_tier`、`thermo_status`、`thermo_scope_actual`、`n_hit`、`n_valid`、`post_opt_pass_rate`；
  - `conformer_source` 只列 `conformers.xyz`。
- F2 的 `conformer_job_types` 保持 `("conformer_search",)`。
- **透传（裁定表 D5；本计划 D18）**：F2 provenance 增 `energy_basis`、`thermo_scope_actual`、`yield_tier`；T 的 `observations` 增 `energy_basis` 列（或从 asset evidence 透传）。ML 侧按 `energy_basis` 过滤/分层，混用必须显式声明。
- **不升全局 `feature_version`**：本阶段只加 provenance 字段；要对 `F2.*` 语义做正式版本升级，必须同时改 parquet 列契约与 T 的读取，另立任务。

---

## 6　配置

```yaml
v5:
  avgflow:
    enabled: true
    repo: /path/to/avgflow
    python: /path/to/venv/bin/python
    checkpoint: /path/to/avgflow_64m.pkl
    generation_config: /path/to/avgflow_64m_gen.yaml
    device: gpu
    batch_size: 64
    batch_fallbacks: [32, 16]
    n_steps: 100
    solver: euler
    t_schedule: uniform
    max_atoms_exclusive: 100   # 严格 <100；避开 ARPACK 分支
    timeout_seconds: 10800     # 单 species 自适应生成全程（含 16384 上限）
    gpu_lease_seconds: 3600    # GPU 文件锁按轮持有（单轮 ≈21 min）；job 级 lease 见 resources.lease_seconds
    fallback_engine: null

  engine_versions:
    avgflow: "64M (ICML 2025)"   # 新增；会让所有 L4 job_key 变化，旧 run 不复用

  # 增量：只保留 profiles.py / runner.py 实际读取的键
  resources:
    total_cores: 20
    max_workers: 1             # 串行执行（本计划 D15）
    max_attempts: 2
    lease_seconds: 32400       # ≥ 单 job 上限（CPU ≤8 h）；或实现心跳续租

  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      description: >-
        AvgFlow 64M GPU generation + CPU GFN2/HF-3c/xTB-mRRHO refinement;
        6 kcal electronic candidate window; free-energy-only final ensemble
        (top100 + hit-count guard)
      conformer_roles: ["active_species", "product"]
      jobs:
        conformer_generate:
          engine: avgflow
          task: conformer_generate
          resource_class: gpu
          parameters:
            target_accepted: 256
            max_raw_conformers: 16384
            round_raw_size: 2048
            stereo:
              require_explicit: true
              rescue_global_mirror: true
              exclude_nitrogen_centres: true
        conformer_search:
          engine: xtb                  # 该 job 的主执行引擎（裁定表 D2）；HF-3c 在 thermochemistry 里
          task: conformer_search
          resource_class: cpu
          method: GFN2-xTB
          solvent: ""
          solvent_model: ALPB
          energy_window_kcal: 6.0      # 电子候选窗（内部）
          retention_rule: free_energy_only
          deduplicate: true
          parameters:
            stereo:
              require_explicit: true
              rescue_global_mirror: true
              exclude_nitrogen_centres: true
              post_opt_check: true         # 裁定表 D8：opt 后无条件复跑同一过滤器（pass<0.99 警告、<0.95 failed）
              min_accepted: 256
              low_yield_ceiling: 512       # 256–511 = low_yield
            relaxation:
              opt_level: normal
              retry_cycles: 500
              per_conformer_timeout_seconds: 600
              max_failure_fraction: 0.05
            retention:
              energy_window_kcal: 6.0
              rmsd_threshold_A: 0.5
              max_retained: 1000
              min_retained: 20
            thermochemistry:
              enabled: true
              scope: top100
              max_pool: 1000
              hit_count_guard:            # 裁定表 D4：top100 命中 <5 自动 escalated 到 all
                enabled: true
                min_hit: 5
                escalate_to: all
              temperature_k: 298.15
              electronic:
                engine: orca
                method: HF-3c
                parallel_jobs: 20
                cores_per_job: 1
              mrrho:
                engine: xtb
                gfn_level: 2
                bhess_level: normal
                sthr: 50.0
                imagthr: -100.0
                parallel_jobs: 20
                cores_per_job: 1
                failure_policy: defer
              selection:
                basis: E_HF3c_plus_G_RRHO
                require_free_energy: true
                ensemble_energy_basis: free_energy
        single_point:
          engine: orca
          task: sp
          method: HF-3c
          basis: ""
          aux_basis: ""
          grid: ""
          solvent: ""
          solvent_model: CPCM
```

`_JOB_SPEC_FIELDS` / `_JOB_SPEC_CACHE_FIELDS` 都要加 `parameters`；`resource_class` 单独放入 obligation，不进 job_key。

实现注意（契约审核结论）：
- `_resolve_job_spec` 必须对 Mapping 深拷贝（不能走 `_text()` 字符串化），否则 `job_options` 与 job_key 会依赖 YAML 键序。
- `expected_evidence["conformer_search"]["retention_rule"]` 改 `free_energy_only`（只有 L4 含该 job）。
- `v5.engine_versions` 加 `avgflow` 后，`obligations.py` 的 `engine_version = v5.engine_versions[engine]` 才不空。

---

## 7　工作分解

### Phase 0　契约与脚手架（1 d）

| ID | 任务 | 产出 |
|---|---|---|
| P0-1 | 冻结双 job 契约；更新设计/计划；**文档口径唯一检查**（裁定表 D14 的 grep：engine、`retention_rule`、旧数字、旧门槛） | docs |
| P0-2 | `contracts.JOB_TYPES` 加 `conformer_generate`；`STATUSES` 补 `waiting_dependency`；L4 描述 | code |
| P0-3 | 配置骨架：两个 job、资源增量、profile id、`engine_versions.avgflow`、`retention_rule`、`hit_count_guard` | yaml |
| P0-4 | 空模块/测试；记录未提交改动 | scaffold |

**Gate G0**：契约评审通过；**计划 / 设计 / 契约文档 / AGENTS 四处口径唯一**（裁定表 D14 grep 无冲突：GPU job 只用 `avgflow`、CPU job 只用 `xtb`、`retention_rule` 只有 `free_energy_only`、无旧数字与旧验收门槛）；现有测试不回归。

### Phase 1　GPU job（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P1-1 | `scripts/v5/avgflow_generate.py`：load ckpt once、2×2048、raw+manifest、resume、exit 10–13；`natoms<100` 预检 | P0 |
| P1-2 | `utils/avgflow_interface.py`：preflight、subprocess、manifest、符号表断言、GPU 文件锁 | P1-1 |
| P1-3 | `conformer/generate.py`：GPU job 编排 + GPU asset（files/evidence `generator`、`energy=None`） | P1-2 |
| P1-4 | `profiles`/`obligations`：L4 三条 obligation 链、`resource_class`、`depends_on` 硬前置、`parameters` | P1-3 |
| P1-5 | `executor`：`conformer_generate` 分派；`engine_version` 读 obligation；dry-run `status=skipped`（裁定表 D12） | P1-4 |
| P1-6 | 单测：mock 生成、exit codes、资产、job_key、dry-run 不产 done 假资产 | P1-5 |
| P1-7 | 真实 GPU 冒烟：1 species × 256 帧 | P1-5 |

**Gate G1**：GPU job 只产 raw+manifest，不调用 xTB/ORCA；exit codes 正确；asset 可读（`engine=avgflow`、`energy=None`、files 含 raw）；`--class gpu` 只跑该 job；dry-run 资产为 `skipped` 且不可被 F2/F3 消费。

### Phase 2　CPU job（3–4 d）— **已实现**

| ID | 任务 | 依赖 |
|---|---|---|
| P2-1 | `utils/stereo_filter.py` + tests：raw 过滤、**opt 后同一过滤器复检**、镜像坐标写死、E/Z 统一用 `AssignStereochemistry`；`test_v5_stereo_postopt.py` | G1 |
| P2-2 | `utils/conformer_ensemble.py` + tests | G1 |
| P2-3 | `qc_jobs.run_conformer_search` + `run_xtb_ensemble` + `xtb_runner` 的 `--sp`/每帧 work_dir | G1 |
| P2-4 | `conformer/refine.py`：stereo→opt→post-opt 复检→dedup→6 kcal→candidates | P2-1/2/3 |
| P2-5 | `executor` CPU 分派；从 `qc_asset` 显式解析上游 raw+hash；依赖缺失/文件缺失 `waiting_dependency`；asset evidence | P2-4 |
| P2-6 | 单测：stereo/dedup/6 kcal/依赖缺失/`_input_for` 不回落/job_key 随 epoch 变/raw hash 不一致标 stale/资产不合并（`test_v5_asset_merge.py`） | P2-5 |
| P2-7 | 离线回放（**candidates 口径**）：13 物种前 4096 raw → 过滤 → opt → dedup → 6 kcal，与 CREST 系综对比 | P2-5 |

**Gate G2（技术）**：CPU job 只读 GPU raw；上游未 done → `waiting_dependency`；上游文件缺失/哈希不符 → failed；`_input_for` 不回落；6 kcal 候选 ≤1000；job_key 随 epoch/GPU key 变，执行时校验 raw hash；`post_opt_pass_rate` 门槛生效；`--class cpu` 只跑该 job。

**Gate G2（科学，manual；产物落 `.v5_local/reports/p2_replay.md`）**：
- 全局最低能盆地命中 **12/13**（052_1 例外，备注「4096 首现 #7872」；052_1 单独 8192 时另记）；
- CREST ≤1 kcal 盆地召回按盆地数分档：盆地 ≤10 → ≥90%；11–19 → ≥85%；≥20 只记录、不设门槛；
- 034_1 12/13（#4120 临界，记录即可）；039_1 6/6（4096 覆盖 #467；400 帧探针的 5/6 不算数）。
- 以上是**观测报告**，不是 13 物种全覆盖承诺。

### Phase 3　热化学（2–3 d）— **已实现**

| ID | 任务 | 依赖 |
|---|---|---|
| P3-1 | `qc_jobs` HF-3c 批量（1 core/job，20 并发） | G2 |
| P3-2 | `utils/thermo_ensemble.py`：top100/all、**hit-count guard**、G、布居、`thermo.json` | P3-1 |
| P3-3 | `refine.py` stage 4b：只保留 G 帧、best=G-min、defer、`thermo_status` | P3-2 |
| P3-4 | 单测：G/布居/虚频/失败/JSON/guard/escalation | P3-3 |
| P3-5 | 真实 thermo 冒烟：034_1 top100。**输入来源写清**：复用 `.ds_scratch/avgflow_wf_probe/hf3c150`、`mrrho150` 探针产物，或先单物种跑 candidates 再 thermo（二选一，别等 13 物种） | P3-3 |
| P3-6 | 离线回放（**G 口径**）：pilot 物种跑 top100 vs all，报告布居覆盖率/`n_hit`/missing | P3-5 |

**Gate G3**：`conformers.xyz` 每帧有 G；`n_conformers` = 文件帧数；top100 命中 `n_hit<5` 时自动 `all_escalated`；`population_sum≈1`；`thermo_status` 路径正确；最终 `n_imag=0`。

### Phase 4a　调度与依赖（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P4a-1 | **（已实现）** `rph-c run --class gpu\|cpu` 过滤；依赖未完成/文件缺失 → `waiting_dependency`（不占 lease） | G3 |
| P4a-2 | **（已实现）** 复用 out_dir 时的 supersede：同 species/job_type/job_spec 只留本次 done；旧 done 标 superseded + `superseded_by`；本次失败保留旧 done；real 优先于 synthetic（本计划 D16） | P4a-1 |
| P4a-3 | **（部分实现）** 串行硬规则已写进文档、lease 提升到 32400；单进程守卫 / GPU 文件锁 / 双进程模拟测试待补 | P4a-2 |
| P4a-4 | **（已实现）** supersede 语义（成功后才标 `superseded`、失败保留旧 done）+ `test_v5_recompute_epoch.py`；`test_v5_asset_merge.py` 待补 | P4a-3 |

**Gate G4a**：GPU 任务不碰 CPU 资源、CPU 任务不碰 GPU；CPU 抢跑被 `waiting_dependency` 拦截；旧 profile 资产被 supersede；同 species 不会出现两份可读系综。

### Phase 4b　重算与共享盘（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P4b-1 | **（已实现）** `recompute_epoch` 按 scope 存 `job_state.meta`；`plan --recompute` 触发 replan | G4a |
| P4b-2 | **（已实现）** `--recompute generate/search/thermo/all` + supersede；CPU 阶段在 job 目录内逐阶段复用（stereo/opt/thermo 文件 + hash），失败重试不丢已完成阶段 | P4b-1 |
| P4b-3 | 测试：epoch→key、replan、raw hash 校验、thermo 复用 candidates、字节级可复现 | P4b-2 |
| P4b-4 | **（部分实现）** `journal_mode` 可配（config/CLI 覆盖）且 `lease_seconds=32400` 已生效；NFS 实测与心跳续租待补 | P4b-3 |

**Gate G4b**：重算三种模式语义正确；旧资产在新 attempt 成功后才 `superseded`；长 job 不因 lease 过期双写；NFS 上 SQLite 无 WAL 风险。

### Phase 5a　row_039/051 端到端（1.5–2 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P5a-1 | GPU 跑 `row_039`/`row_051` generate；GPU 全部 done 后再跑 CPU refine | G4b |
| P5a-2 | F2 读取：`preorganization_energy_kcal` 不 missing；`n_conformers` 与文件帧数一致 | P5a-1 |
| P5a-3 | 失败/低产率/无 GPU/缺 raw 路径 | P5a-1 |

**Gate G5a**：两物种端到端；F2 正常；无 CREST；失败清单可见；系综 100% 目标立体。

### Phase 5b　13 物种 pilot + F2 基线重算（3–4 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P5b-1 | 13 物种自适应 256 合法帧 pilot（top100 + guard；3 物种 all）；已有 4096 raw 仅用于离线覆盖回放，标注历史口径 | G5a |
| P5b-2 | F2 基线重算：`energy_basis`/`thermo_scope_actual`/`yield_tier` 透传后重算特征基线 | P5b-1 |
| P5b-3 | 覆盖率/布居/立体/热化学报告（落 `.v5_local/reports/`） | P5b-1 |
| P5b-4 | 文档/CHANGELOG/回滚 | P5b-3 |

**Gate G5（科学，manual；产物落 `.v5_local/reports/p5_pilot.md`）**：
- F2 `preorganization_energy_kcal` 不得 missing；报告分布，不硬套 0.3 kcal；
- top100 布居覆盖率（3 物种含 052_1，vs all）≥98%；不达标 → 该物种自动 escalated；
- 最终 `conformers.xyz` 每帧有 G；`n_conformers` = 文件帧数；100% 目标立体；
- 热化学 HF-3c/mRRHO 成功率 ≥95%；最终 `n_imag=0`；
- 成本观测（不是门槛）：GPU ≈21 min/物种（4096 raw，68 原子）；CPU ≈1.4–1.5 h 负载 / 1.5–1.8 h 预算/物种（top100，按 18.25 s 负载中位）。

### Phase 6　加固与发布（1.5–3 d）

| ID | 任务 |
|---|---|
| P6-1 | 批次 preflight + 覆盖率报告 |
| P6-2 | CI V5 step（mock only）+ `py_compile` |
| P6-3 | 性能调优（GPU batch、xTB 20 路、ORCA scratch） |
| P6-4 | 发布/runbook/回滚 |
| P6-5 | **ML rebaseline / retrain（单列）**：按 `energy_basis` 过滤/分层，`yield_tier` 加权/剔除，重算基线并重训 |

**Gate G6**：CI 绿；11 边 pilot；默认 profile 切换；回滚到 CREST profile 可用；ML 基线有新旧对照。

总计 **18–26 人日 / 5–6 周**（含两个队列的等待、pilot 与返工）。

**成本口径（当前）**：GPU 自适应 `target_accepted=256`、`max_raw_conformers=16384`；GFN2 opt 按 200 帧 40 并发实测中位 18.25 s（p90 33 s）估；热化学 top100 + hit-count guard；052_1/051_1 的覆盖率例外单列，不据此调门槛。已有 4096 raw 的回放只作离线覆盖对照，不是生产预算。

---

## 8　测试计划

### 8.1 单元/契约（CI 可跑，全部 mock/合成）

| 文件 | 覆盖 | 方式 |
|---|---|---|
| `test_v5_avgflow_adapter.py` | launcher 请求/manifest、mock subprocess、exit 10–13、符号表；自适应 target accepted/exit 14 | mock |
| `test_v5_stereo_postopt.py` | post-opt 复检 + GPU prefiltered accepted 跳过 raw gate | 合成 |
| `test_v5_stereo_filter.py` | 目标提取、镜像、局部反转、E/Z、伪中心、排除 N | 合成构象 |
| `test_v5_stereo_postopt.py` | 镜像帧 → 最终 best 是目标构型；opt 后翻转帧被丢弃；镜像坐标/hash 落盘 | 合成构象 |
| `test_v5_conformer_ensemble.py` | 6 kcal、对称 RMSD dedup、排序、XYZ/energies、cap | 合成 |
| `test_v5_thermo_ensemble.py` | top100/all、G、布居、虚频、defer、JSON、hit guard | mock |
| `test_v5_asset_merge.py` | 同 species 两份 done `conformer_search` 不被 F2 合并；supersede 只在新 attempt 成功后；`_flush_assets` 写前重读 | 合成 |
| `test_v5_conformer_engines.py` | 两个 job 的 profile、`parameters`、`resource_class`、job_key | mock |
| `test_v5_l4_two_jobs.py` | L4 三条 obligation、依赖顺序、GPU 未完成时 CPU `waiting_dependency` | mock |
| `test_v5_l4_real_mocked.py` | `--class gpu/cpu`、recompute、asset 校验、F2 读取、resume | mock |
| `test_v5_planning.py` | 修 dry-run 假阳性（新 job `status=skipped`）；L4 计数/顺序；`expected_evidence=free_energy_only` | mock |
| `test_v5_features.py` | F2 provenance：`energy_basis`/`thermo_scope_actual`/`yield_tier`；`candidates.xyz` 不被抓进 `conformer_source` | 合成 asset |
| `test_v5_executor.py` | executor 分派/`engine_version` 读 obligation/依赖资产解析（raw+hash） | mock |
| `test_v5_m0_integration.py` | M0 全链路（dry-run + mocked real） | mock |

### 8.2 重算测试

| 场景 | 断言 |
|---|---|
| `--recompute generate` | 新 raw hash；epoch 变；触发 replan；CPU job_key 变 |
| `--recompute search` | raw 不变；新 CPU job_key/资产；GPU asset 保留 |
| `--recompute thermo` | candidates 不变；只重跑 HF-3c/mRRHO；同一资产原地更新 |
| `--recompute all` | 两 job 都重算；旧资产在新 attempt 成功后才 `superseded` |
| 依赖未完成 | CPU job `waiting_dependency`，不失败、不占 lease、不回落 RDKit 几何 |
| 旧 profile out_dir | 推荐 fresh；复用目录时旧 done 被 supersede，F2 只见最新一份 |

### 8.3 双节点/真实冒烟（手动，需真实 GPU/ORCA/xTB）

1. GPU 节点：`rph-c run ... --class gpu`，确认无 xTB/ORCA 子进程。
2. CPU 节点：确认 GPU 全部 done 后再 `--class cpu`，确认无 GPU 子进程。
3. 两个进程共享 out_dir：串行规则生效；lease 不冲突。
4. `row_039`/`row_051`；F2；成本。
5. 13 物种 pilot：top100 + guard；3 物种 all。

### 8.4 CI

```bash
python -m py_compile scripts/v5/avgflow_generate.py
pytest -q \
  tests/test_v5_contracts.py tests/test_v5_mechanism.py \
  tests/test_v5_mapping.py tests/test_v5_planning.py \
  tests/test_v5_l4_two_jobs.py tests/test_v5_l4_conformer_roles.py \
  tests/test_v5_executor.py tests/test_v5_conformers.py \
  tests/test_v5_recompute_robustness.py tests/test_v5_recompute_epoch.py \
  tests/test_v5_features.py tests/test_v5_m0_integration.py \
  tests/test_v5_ml.py
```

与 `.github/workflows/ci.yml:51-69` 的 V5 step 一致；**全部 mock/合成**，不依赖 GPU/ORCA/xTB。Phase 2 新增的 `test_v5_stereo_filter.py`、`test_v5_stereo_postopt.py`、`test_v5_conformer_ensemble.py`、`test_v5_thermo_ensemble.py`、`test_v5_asset_merge.py`、`test_v5_l4_real_mocked.py` 随 Phase 2 一起加入 CI。真实冒烟只在 §8.3 手动跑。

---

## 9　风险

| ID | 风险 | 缓解 |
|---|---|---|
| R1 | GPU/CPU 节点不共享文件系统 | 本阶段只支持共享 `--out`（本计划 D15）；非共享盘写进部署约束，不做内建 sync step（开放问题 1 已关闭） |
| R2 | 两进程/长作业同时写 ledger；NFS 上 SQLite WAL 不安全 | 串行硬规则 + 单写者；`journal_mode=DELETE` 或 ledger 放本地盘；`_flush_assets` 写前重读 |
| R3 | lease 过期（默认 900 s 远小于 CPU 8 h） | `lease_seconds: 32400` ≥ 单 job 上限，或心跳续租；长 job 测试 |
| R4 | CPU job 在 GPU 未完成时启动，或静默回落 RDKit 几何 | `depends_on` 硬前置 + `waiting_dependency`；从 `qc_asset` 显式解析 raw+hash；禁 `_input_for` 回落 |
| R5 | GPU 重算未使 CPU 失效 | `recompute_epoch` 存 `job_state.meta`；`--recompute` 触发 replan；执行时校验 raw hash |
| R6 | `conformer_generate` 被 F2 误读 / 同 species 两份系综 | F2 `conformer_job_types` 只含 `conformer_search`；单一份守卫 fail loud；契约测试 |
| R7 | 无 GPU 节点 | preflight exit 10；纯替换下 hard fail，不回退 |
| R8 | ORCA 许可/并发（HF-3c 20 并发可能超 seat） | `parallel_jobs` 可降；许可不足时排队不失败；pilot 实测 |
| R9 | CUDA/JAX/驱动版本矩阵不匹配 | avgflow venv 固定 jax 版本；版本写进 `generation_manifest.json`；preflight 校验 |
| R10 | 权重获取（950 MB / 目录 3.05 GiB）与哈希 | 本地固定路径 + sha256；不进公开仓库；缺失/不符 exit 13 |
| R11 | 磁盘/存储（4096 raw + opt + thermo） | 写前空间检查；清理 tmp/临时文件；整批按 <5 GB 预算 |
| R12 | 低产率与 top100 截断导致 F2 特征失真 | `yield_tier` 透传；hit-count guard；pilot 报告分布，不设旧门槛 |
| R13 | 100 原子附近性能/ARPACK | 严格 `<100`；99 原子按 1.5–2× 成本估；pilot 实测 |
| R14 | 现有未提交改动 | P0-4 记录；只加不删；分 hunk 合并 |

---

## 10　开放问题

**已关闭**：

- ~~非共享盘是否需要内建 `sync` step？~~（原问题 1）→ 本阶段只支持共享盘；不做内建 sync，部署约束写进 runbook（风险 R1）。
- ~~权重/venv 路径如何给？~~（原问题 5）→ 固定写在 `v5.avgflow.{repo,python,checkpoint}` + checkpoint sha256 校验；不做运行期传参；不进公开仓库。
- ~~CI 是否 gate V5？~~（原问题 6）→ 加 `v5-contract` step（mock only）；真实冒烟仍手动。

**保留**：

- L4 SP 是否扩 per-conformer（原问题 2；仍建议 best-only）。
- 最终保留 1000 是否改（原问题 3；F2 cap 契约）。
- `--class all` 在单节点上是否允许并行启动 GPU+CPU（原问题 4；按本计划 D15 默认串行，只用于开发机）。

**新增**：

- 是否接受串行执行的代价：同一 `--out` GPU 完成后再启 CPU，牺牲 GPU/CPU 队列重叠，换取 F2 不混读与 ledger 单写。默认接受（本计划 D15）；若要并行，先把 `_flush_assets` 改成写前重读 + merge、ledger 换本地盘或加锁。

---

*本计划以「同一 `--out` 串行、GPU 任务不跑 CPU 计算、CPU 任务不占 GPU、GPU 完成后再启 CPU、两个 job 可独立重算、F2 只见一份自由能系综」为硬约束。*
