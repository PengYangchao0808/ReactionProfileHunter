# V5-L4 AvgFlow 开发计划（双任务版）

- 版本：v1.1（2026-12-07）
- 变更：把 L4 拆成 **GPU 生成任务** 与 **CPU 后续计算任务** 两个独立 job；两者共享 out_dir 与 job ledger，可分别调度、分别重算。
- 范围：V5 stage 1 的 L4；AvgFlow 64M 替换 CREST；6 kcal 电子候选 + 只保留有自由能的最终系综。
- 对应设计：[`V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`](V5_L4_AVGFLOW_WORKFLOW_DESIGN.md)
- 不改：V4 S0–S4、`qc_asset.v1` 的 `conformer_search` 资产语义、F2 的读取方式。

---

## 1　目标与非目标

### 1.1 目标

1. **生成与计算分属两个 job**：
   - `conformer_generate`（GPU）：只跑 AvgFlow，输出 4096 raw 帧，不调用 xTB/ORCA；
   - `conformer_search`（CPU）：读取 raw 帧，跑立体过滤、GFN2 opt、去重、6 kcal、HF-3c + mRRHO，输出最终自由能系综。
2. 两个 job 可以分别提交到 GPU 节点和 CPU 节点，**GPU 分配不覆盖任何 CPU 计算**。
3. 两个 job 都可独立 resume / recompute：
   - GPU 重算只影响 raw；
   - CPU 重算复用 raw；
   - thermo 重算复用 6 kcal 候选。
4. 运行期零 CREST；F2 仍只读 `conformer_search` 资产。
5. 最终 `conformers.xyz` 只含有自由能的帧（默认 top100），按 G 升序。

### 1.2 非目标

- 不改 V4 S0–S4。
- 不新增 `job_type` 给 F2；`conformer_generate` 是新的上游 job，F2 不读。
- 不做 AvgFlow 微调/重训。
- 不把权重或 scratch 产物提交进公开仓库。
- 不在一个 job 内同时申请 GPU 和 CPU 大块资源。

---

## 2　已冻结的决策

| 编号 | 决策 |
|---|---|
| D1 | 纯 AvgFlow，无 CREST 回退 |
| D2 | 每 species 4096 raw；`budget_mode: raw` |
| D3 | 6.0 kcal 电子候选；dedup RMSD<0.5 Å |
| D4 | 热化学默认 `top100`；`all` 可选（cap 1000） |
| D5 | 只保留有自由能的帧：`conformers.xyz` = 成功 G 帧，按 G 升序；best=G-min |
| D6 | 立体过滤在 GFN2 opt 之前；排除 N；镜像救援 |
| D7 | 原子序：`mapped_smiles` + 自研 launcher，零回映 |
| D8 | accepted <128 failed；128–511 low_yield；≥512 normal |
| D9 | thermo 失败 `defer`：只留成功 G 帧，标 `thermo_incomplete` |
| D10 | 外部 QC 走 `qc_jobs`；AvgFlow 走 `utils/avgflow_interface.py` 子进程边界 |
| **D11** | **拆成两个 job：`conformer_generate`（GPU）+ `conformer_search`（CPU）；CPU job 依赖 GPU job** |
| **D12** | **obligation 带 `resource_class: gpu|cpu`；`rph-c run --class gpu|cpu` 只跑对应子集** |
| **D13** | **`--recompute {generate|search|thermo|all}`；重算通过 raw/manifest hash 使下游 job_key 失效，旧资产标 superseded** |
| **D14** | **只处理 natoms < 100 的体系**；`max_atoms_exclusive: 100`；避开 AvgFlow `data_utils.py:163,178` 的 ARPACK 分支；成本按 68 原子实测，99 原子估 1.5–2× |

---

## 3　架构与模块边界

```text
┌──────────────────────── GPU 节点 ────────────────────────┐
│ rph-c run --class gpu --level L4                         │
│   obligation: conformer_generate (engine=avgflow)        │
│   rph_core/v5/planning/conformer/generate.py             │
│     preflight GPU → AvgFlow 4096 raw                      │
│     → raw.xyz + generation_manifest.json                  │
│     → qc_asset(conformer_generate, status=done)           │
│   资源：1 GPU + 少量 CPU；不跑 xTB/ORCA                   │
└───────────────────────┬───────────────────────────────────┘
                        │ 共享 out_dir / ledger（NFS）
┌───────────────────────▼────────────────────────── CPU 节点 ─┐
│ rph-c run --class cpu --level L4                            │
│   obligation: conformer_search (engine=xtb/orca)            │
│   依赖：conformer_generate 的 raw.xyz + manifest            │
│   rph_core/v5/planning/conformer/refine.py                  │
│     stereo filter → GFN2 opt → dedup → 6 kcal               │
│     → thermo (HF-3c + mRRHO, top100/all)                    │
│     → conformers.xyz（只含 G 帧）→ best → evidence          │
│   资源：20 CPU cores；不申请 GPU                           │
└─────────────────────────────────────────────────────────────┘
```

### 3.1 新增/修改文件

| 文件 | 动作 | 职责 |
|---|---|---|
| `scripts/v5/avgflow_generate.py` | 新增 | avgflow venv 内运行；load ckpt once、批量 species、写 raw + manifest |
| `rph_core/utils/avgflow_interface.py` | 新增 | 主环境 subprocess 边界；preflight、请求、manifest、exit codes |
| `rph_core/utils/stereo_filter.py` | 新增 | 目标立体集合、逐帧判定、镜像救援 |
| `rph_core/utils/conformer_ensemble.py` | 新增 | 6 kcal 窗、对称 RMSD dedup、排序、XYZ/energies |
| `rph_core/utils/thermo_ensemble.py` | 新增 | top100/all 池、HF-3c/mRRHO 编排、G/布居、`thermo.json` |
| `rph_core/v5/planning/conformer/generate.py` | 新增 | GPU job：preflight + AvgFlow + 资产 |
| `rph_core/v5/planning/conformer/refine.py` | 新增 | CPU job：stereo→GFN2→dedup→6 kcal→thermo→best |
| `rph_core/v5/planning/executor.py` | 修改 | 两个 job 的分派；engine_version；evidence |
| `rph_core/v5/planning/profiles.py` | 修改 | L4 计划两条 job；`_JOB_SPEC_FIELDS` 加 `parameters` |
| `rph_core/v5/planning/obligations.py` | 修改 | `_JOB_SPEC_CACHE_FIELDS` 加 `parameters`；obligation 加 `resource_class` |
| `rph_core/v5/planning/runner.py` / `cli.py` | 修改 | `--class gpu|cpu` 过滤；`--recompute` 语义；依赖未完成时 skip |
| `rph_core/v5/contracts.py` | 修改 | `JOB_TYPES` 加 `conformer_generate`；L4 描述 |
| `config/defaults.yaml` | 修改 | 两个 job spec；GPU/CPU 资源；profile id |
| `.github/workflows/ci.yml` | 修改 | V5 测试 step |
| `tests/test_v5_*.py` | 新增 | 见 §7 |

### 3.2 两个 job 的契约

#### Job A：`conformer_generate`（GPU）

- 输入：`mapped_smiles`、`n_seeds_raw=4096`、`job_seed`、`np_seed`、checkpoint sha、`n_steps`、`batch`。
- 输出：
  - `work/jobs/<ob_id>/raw.xyz`：4096 帧，`AddHs(mapped)` 原子序；
  - `generation_manifest.json`：`atom_order.symbols` + hash、ckpt sha、seed、rounds、`n_frames`、`complete`；
  - `avgflow.log`。
- 资产：`job_type="conformer_generate"`，`status=done`，`energy=None`，`files` 含 raw/manifest/log，evidence `avgflow`。
- 资源：`resource_class="gpu"`；1 GPU；不跑任何 xTB/ORCA。
- 失败：exit 10/11/12/13 → `failed`；不生成 assets。

#### Job B：`conformer_search`（CPU）

- 依赖：Job A `status=done`，且 raw/manifest 可读。
- 输入：raw.xyz + manifest；stereo/opt/dedup/thermo 参数。
- 输出：
  - `candidates.xyz`（6 kcal 电子候选，内部）；
  - `conformers.xyz`（**只含有 G 的帧**，按 G 升序，注释 `G_total`）；
  - `conformers.energies`（相对 G kcal）；
  - `thermo.json`（HF-3c、G_RRHO、G、布居、G_conf）；
  - `best_conformer.xyz`（G-min）；
  - `stereo.jsonl`、`opt/`、`avgflow_refine.log`。
- 资产：`job_type="conformer_search"`（F2 读取），evidence `conformer_ensemble` + `thermochemistry`，`energy_method="HF-3c + GFN2-xTB mRRHO"`。
- 资源：`resource_class="cpu"`；20 cores；1 core/job for xTB，ORCA 1 core/job。
- 失败：raw 缺失 → `missing_raw_ensemble`；成功 G 帧<20 → failed；thermo 部分失败 → 只留成功 G 帧 + `thermo_incomplete`。

#### 依赖与缓存

- Job B 的 `depends_on` 指向 Job A 的 `obligation_id`。
- Job B 的 `job_key` 在**计划层**包含 GPU obligation 的 `job_key` + `recompute_epoch`（执行前拿不到 raw hash，不能直接写 raw hash）。
- `--recompute generate` 递增 `recompute_epoch`，GPU/CPU 的 job_key 同时变；Job B 执行时再校验 `generation_manifest.json` 的 `raw_sha256` 与 asset evidence，不一致则标 stale/superseded。
- Job A 的 `job_key` 包含 checkpoint sha、model、n_steps、n_frames、mapped_smiles hash、seed、`recompute_epoch`。
- `resource_class` 不进 job_key（只影响调度）。

---

## 4　调度、资源与重算

### 4.1 资源类

```yaml
v5:
  resources:
    gpu_devices: 1
    cpu_workers: 20
    xtb_ensemble_workers: 20
    orca_parallel_jobs: 20
```

- Job A 资源请求：`{"gpu": 1, "cores": 4}`（launcher 本身 CPU 很轻）。
- Job B 资源请求：`{"gpu": 0, "cores": 20}`。
- 集群提交：
  - GPU 任务：`rph-c plan --level L4 --graph ... --out <out>` → `rph-c run --level L4 --class gpu --real --resume`；
  - CPU 任务：同一 `--out` → `rph-c run --level L4 --class cpu --real --resume`。
- `--class` 过滤发生在 CLI/runner 层：只把匹配 `resource_class` 的 obligation 交给 `run_pending`；其余保持 pending，CPU 任务后续能继续。
- 依赖未完成的 CPU obligation：runner 标记 `waiting_dependency`（不失败、不占 lease），等 GPU 任务完成后再跑。

### 4.2 重算（recompute）

```bash
rph-c run --level L4 --class gpu --recompute generate --real
rph-c run --level L4 --class cpu --recompute search   --real
rph-c run --level L4 --class cpu --recompute thermo   --real
rph-c run --level L4 --class all  --recompute all     --real
```

| 模式 | 动作 | 下游 |
|---|---|---|
| `generate` | 归档旧 `conformer_generate` 资产与 raw；`recompute_epoch += 1`；重跑 GPU | CPU job_key 因 epoch/GPU key 变化失效；执行时再校验 raw hash；旧 CPU 资产 `superseded` |
| `search` | 归档旧 `conformer_search` 资产与 `candidates/conformers/thermo`；复用 raw 重跑 CPU | raw 不动；GPU 资产保留 |
| `thermo` | 归档 `thermo.json`/`conformers.*`/`best`；复用 `candidates.xyz` 只重跑 stage 4b | 省去 stereo/GFN2 |
| `all` | 两者都重算 | 全链路 |

实现要点：
- 归档复用 `utils/superseded_archive.py` 的语义；不删除可用旧资产，只标 `superseded`。
- 重算前 `store.mark_superseded`；新 attempt 的 asset_id 用新 job_key。
- `--resume` 默认复用 done；`--recompute` 显式强制。

### 4.3　断点与续算矩阵

| 中断位置 | 已落盘检查点 | 重启行为（`--resume`） | 强制重算 |
|---|---|---|---|
| GPU 第 r 轮生成 | `raw_round_<r>.xyz` + `round_<r>.json` | 已完成轮复用，只补缺失轮；`generation_manifest.json` 最后写，作为完成提交点 | `--recompute generate` |
| GPU 全部完成 | `raw.xyz` + `generation_manifest.json` | 校验 manifest/raw hash 后跳过整个 GPU job | `--recompute generate` |
| stereo filter | `accepted.xyz` + `stereo.jsonl` + 摘要 | 跳过；只对缺失帧重跑 | `--recompute search` |
| GFN2 opt | `opt/<conf_id>/xtbopt.xyz` + `energies.jsonl` | 逐构象跳过已完成项；失败项重试 1 次 | `--recompute search` |
| 6 kcal + dedup | `candidates.xyz` + `candidates.json` | 跳过；直接进 thermo | `--recompute search` |
| HF-3c SP | `thermo/<conf_id>/hf3c.out` | 逐构象跳过 | `--recompute thermo` |
| xTB mRRHO | `thermo/<conf_id>/xtb_enso.json` | 逐构象跳过；失败/虚频项重试或排除 | `--recompute thermo` |
| 最终 `thermo.json` | 原子写，最后提交 | 已完成则跳过；缺失则从逐构象结果重建 | `--recompute thermo` |
| 最终资产 | `qc_asset` done | `run_pending` 的 idempotency 直接复用 | `--recompute all/search` |

**硬规则**：
- 所有中间文件先写 `.tmp` 再 `os.replace`；`manifest.json`/`thermo.json` 最后写，作为阶段完成提交点。
- 断点续算只复用“文件 + hash/方法栈都匹配”的结果；不匹配就当缺失，不猜。
- `run_pending` 的 `resume` 只解决 obligation 级复用；AvgFlow 内部的逐轮/逐构象续算必须在 P1/P2 显式实现，不能只靠外层重试。

### 4.4　共享文件系统与 ledger

- 两个任务必须指向同一个 `--out`（NFS/共享盘）；SQLite ledger 用文件锁/lease，避免 GPU/CPU 同时写同一 job。
- 如果集群节点不共享文件系统，则必须先把 GPU 的 `raw.xyz` + manifest 同步到 CPU 节点；本计划按共享盘设计，非共享盘作为风险 R6。

---

## 5　数据契约

### 5.1 GPU job 产物

```text
<out>/work/jobs/<gpu_ob_id>/
├── raw.xyz
├── generation_manifest.json
└── avgflow.log
```

### 5.2 CPU job 产物

```text
<out>/work/jobs/<cpu_ob_id>/
├── candidates.xyz / candidates.energies     # 6 kcal 电子候选（内部）
├── stereo.jsonl
├── opt/<conf_id>/xtbopt.xyz
├── thermo.json
├── conformers.xyz / conformers.energies     # 只含有 G 的帧
├── best_conformer.xyz
└── refine.log
```

### 5.3 `thermo.json`

```json
{
  "schema_version": "l4_thermo.v1",
  "scope": "top100",
  "temperature_k": 298.15,
  "electronic_method": "HF-3c",
  "thermo_method": "GFN2-xTB SPH+mRRHO",
  "ranking_formula": "E_HF3c + G_RRHO",
  "n_pool": 100, "n_hf3c_ok": 100, "n_mrrho_ok": 98, "n_rejected": 2,
  "status": "complete",
  "best_thermo": "conf_000001", "best_electronic": "conf_000001",
  "conformers": [
    {"conf_id": "conf_000001", "e_hf3c_hartree": -1527.61094768,
     "g_rrho_hartree": 0.50999344, "g_total_hartree": -1527.10095424,
     "relative_g_kcal": 0.0, "boltzmann_population": 0.137,
     "n_imag": 0, "status": "ok"}
  ],
  "ensemble": {"z_rel": 7.31, "g_conf_kcal": -1.18, "population_sum": 1.0}
}
```

### 5.4 资产

- GPU asset：`job_type="conformer_generate"`；F2 不读。
- CPU asset：`job_type="conformer_search"`；`conformer_ensemble.energy_method="HF-3c + GFN2-xTB mRRHO"`、`energy_basis="hf3c_plus_mrrho"`、`n_conformers`=成功 G 帧数；`thermochemistry` 块。
- F2 的 `conformer_job_types` 保持 `("conformer_search",)`。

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
    timeout_seconds: 5400
    gpu_lease_seconds: 3600
    fallback_engine: null

  engine_versions:
    avgflow: "64M (ICML 2025)"

  resources:
    gpu_devices: 1
    cpu_workers: 20
    xtb_ensemble_workers: 20
    orca_parallel_jobs: 20

  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      description: >-
        AvgFlow 64M GPU generation + CPU GFN2/HF-3c/xTB-mRRHO refinement;
        6 kcal electronic candidates; free-energy-only final ensemble
      conformer_roles: ["active_species", "product"]
      jobs:
        conformer_generate:
          engine: avgflow
          task: conformer_generate
          resource_class: gpu
          parameters:
            n_seeds_raw: 4096
            round_raw_size: 2048
            max_raw_conformers: 4096
            early_abort_frames: 256
        conformer_search:
          engine: xtb
          task: conformer_search
          resource_class: cpu
          method: GFN2-xTB
          solvent: ""
          solvent_model: ALPB
          energy_window_kcal: 6.0
          retention_rule: free_energy_only
          deduplicate: true
          parameters:
            stereo:
              require_explicit: true
              rescue_global_mirror: true
              exclude_nitrogen_centres: true
              min_accepted: 128
              low_yield_ceiling: 512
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

---

## 7　工作分解

### Phase 0　契约与脚手架（1 d）

| ID | 任务 | 产出 |
|---|---|---|
| P0-1 | 冻结双 job 契约；更新设计/计划 | docs |
| P0-2 | `contracts.JOB_TYPES` 加 `conformer_generate`；L4 描述 | code |
| P0-3 | 配置骨架：两个 job、资源类、profile id | yaml |
| P0-4 | 空模块/测试；记录未提交改动 | scaffold |

**Gate G0**：契约评审通过；现有测试不回归。

### Phase 1　GPU job（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P1-1 | `scripts/v5/avgflow_generate.py`：load ckpt once、2×2048、raw+manifest、resume、exit 10–13；`natoms<100` 预检 | P0 |
| P1-2 | `utils/avgflow_interface.py`：preflight、subprocess、manifest、符号表断言 | P1-1 |
| P1-3 | `conformer/generate.py`：GPU job 编排 + GPU asset | P1-2 |
| P1-4 | `profiles/obligations`：L4 两 job 链、`resource_class`、`parameters` | P1-3 |
| P1-5 | `executor`：`conformer_generate` 分派；`engine_version` 修复 | P1-4 |
| P1-6 | 单测：mock 生成、exit codes、资产、job_key | P1-5 |
| P1-7 | 真实 GPU 冒烟：1 species × 256 帧 | P1-5 |

**Gate G1**：GPU job 只产 raw+manifest，不调用 xTB/ORCA；exit codes 正确；asset 可读；`--class gpu` 只跑该 job。

### Phase 2　CPU job（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P2-1 | `utils/stereo_filter.py` + tests | G1 |
| P2-2 | `utils/conformer_ensemble.py` + tests | G1 |
| P2-3 | `qc_jobs.run_xtb_ensemble` + `xtb_runner` 原语 | G1 |
| P2-4 | `conformer/refine.py`：stereo→opt→dedup→6 kcal→candidates | P2-1/2/3 |
| P2-5 | `executor` CPU 分派；依赖 raw manifest；asset evidence | P2-4 |
| P2-6 | 单测：stereo/dedup/6 kcal/依赖缺失/job_key 随 epoch 变/raw hash 不一致标 stale | P2-5 |
| P2-7 | 离线回放 13 物种（复用 `.npy`） | P2-5 |

**Gate G2**：CPU job 只读 GPU raw；缺 raw 时 failed；6 kcal 候选 ≤1000；job_key 随 `recompute_epoch`/GPU key 变，执行时校验 raw hash；`--class cpu` 只跑该 job。

### Phase 3　热化学（1.5–2 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P3-1 | `qc_jobs` HF-3c 批量（1 core/job，20 并发） | G2 |
| P3-2 | `utils/thermo_ensemble.py`：top100/all、G、布居、`thermo.json` | P3-1 |
| P3-3 | `refine.py` stage 4b：只保留 G 帧、best=G-min、defer | P3-2 |
| P3-4 | 单测：G/布居/虚频/失败/JSON | P3-3 |
| P3-5 | 真实 thermo 冒烟：034_1 top100 | P3-3 |

**Gate G3**：`conformers.xyz` 每帧有 G；`n_valid≈100`；`population_sum≈1`；`thermo_incomplete` 路径正确。

### Phase 4　重算与双节点调度（1–2 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P4-1 | `rph-c run --class gpu|cpu` 过滤；依赖未完成 `waiting_dependency` | G3 |
| P4-2 | `--recompute generate/search/thermo/all` + 归档/superseded | P4-1 |
| P4-3 | 测试：只跑 GPU/只跑 CPU、GPU 重算使 CPU 失效、thermo 复用 candidates | P4-2 |
| P4-4 | 双节点模拟：两个进程共享 out_dir/ledger，lease 不冲突 | P4-3 |

**Gate G4**：GPU 任务不碰 CPU 资源；CPU 任务不碰 GPU；重算三种模式字节级可复现；旧资产 superseded。

### Phase 5　端到端与 pilot（2–3 d）

| ID | 任务 | 依赖 |
|---|---|---|
| P5-1 | GPU 节点跑 13 物种 generate；CPU 节点跑 refine | G4 |
| P5-2 | row_039/row_051 全流程；F2 读取 | P5-1 |
| P5-3 | 13 物种 pilot（4096 raw；top100；3 物种 all） | P5-1 |
| P5-4 | 失败/低产率/无 GPU/缺 raw 路径 | P5-1 |
| P5-5 | 文档/CHANGELOG/回滚 | P5-1 |

**Gate G5**：两节点端到端；F2 正常；无 CREST；单物种 GPU 占用 ≤~25 min；CPU 1.5–1.8 h；失败清单可见。

### Phase 6　加固与发布（1–2 d）

| ID | 任务 |
|---|---|
| P6-1 | 批次 preflight + 覆盖率报告 |
| P6-2 | CI V5 step |
| P6-3 | 性能调优（GPU batch、xTB 20 路、ORCA scratch） |
| P6-4 | 发布/runbook/回滚 |

**Gate G6**：CI 绿；11 边 pilot；默认 profile 切换；回滚到 CREST profile 可用。

总计 **10.5–16.5 人日**，日历 **4–5 周**（含两个队列的等待/pilot）。

---

## 8　测试计划

### 8.1 单元/契约（CI 可跑）

| 文件 | 覆盖 |
|---|---|
| `test_v5_avgflow_adapter.py` | launcher 请求/manifest、mock subprocess、exit 10–13、符号表 |
| `test_v5_stereo_filter.py` | 目标提取、镜像、局部反转、E/Z、伪中心、排除 N |
| `test_v5_conformer_ensemble.py` | 6 kcal、对称 RMSD dedup、排序、XYZ/energies、cap |
| `test_v5_thermo_ensemble.py` | top100/all、G、布居、虚频、defer、JSON |
| `test_v5_conformer_engines.py` | 两个 job 的 profile、`parameters`、`resource_class`、job_key |
| `test_v5_l4_two_jobs.py` | L4 计划两条 obligation、依赖顺序、GPU 未完成时 CPU `waiting_dependency` |
| `test_v5_l4_real_mocked.py` | `--class gpu/cpu`、recompute、asset 校验、F2 读取、resume |
| `test_v5_planning.py` | 修 dry-run 假阳性；L4 计数/顺序 |

### 8.2 重算测试

| 场景 | 断言 |
|---|---|
| `--recompute generate` | 新 raw hash；旧 CPU 资产 superseded；CPU job_key 变 |
| `--recompute search` | raw 不变；新 CPU asset；GPU asset 保留 |
| `--recompute thermo` | candidates 不变；只重跑 HF-3c/mRRHO |
| `--recompute all` | 两 job 都重算；旧资产归档 |
| 依赖未完成 | CPU job `waiting_dependency`，不失败、不占 lease |

### 8.3 双节点/真实冒烟（手动）

1. GPU 节点：`rph-c run --class gpu`，确认无 xTB/ORCA 子进程。
2. CPU 节点：`rph-c run --class cpu`，确认无 GPU 子进程。
3. 两个进程共享 out_dir；lease 不冲突；GPU 未完成时 CPU 等待。
4. row_039/row_051；F2；成本。
5. 13 物种 pilot：top100；3 物种 all。

### 8.4 CI

```bash
pytest -q \
  tests/test_v5_contracts.py tests/test_v5_planning.py \
  tests/test_v5_avgflow_adapter.py tests/test_v5_stereo_filter.py \
  tests/test_v5_conformer_ensemble.py tests/test_v5_thermo_ensemble.py \
  tests/test_v5_conformer_engines.py tests/test_v5_l4_two_jobs.py \
  tests/test_v5_l4_real_mocked.py
```

---

## 9　风险

| ID | 风险 | 缓解 |
|---|---|---|
| R1 | GPU/CPU 节点不共享文件系统 | 明确 `--out` 必须在共享盘；非共享盘需加 sync step（后续） |
| R2 | 两任务同时写 ledger | SQLite lease；`--class` 隔离；测试双进程 |
| R3 | CPU job 在 GPU 未完成时启动 | `waiting_dependency`；CLI 先检查依赖 |
| R4 | GPU 重算未使 CPU 失效 | CPU job_key 含 GPU job_key+epoch；执行时校验 raw hash；测试 |
| R5 | `conformer_generate` 被 F2 误读 | F2 `conformer_job_types` 只含 `conformer_search`；契约测试 |
| R6 | 无 GPU 节点 | preflight exit 10；不静默 CPU |
| R11 | 100 原子附近性能/ARPACK | mRRHO/HF-3c 变慢；≥100 触发 ARPACK | 严格 `<100`；99 原子按 1.5–2× 成本估；pilot 实测 |
| R7 | 低产率物种 accepted 少 | 128/512 分级；pilot 报告 |
| R8 | mRRHO/HF-3c 成本 | 默认 top100；all 仅 3 物种 |
| R9 | F2 只看到 100 帧 | 预期；pilot 重算基线；必要时 all |
| R10 | 现有未提交改动 | P0-4 记录；只加不删；分 hunk 合并 |

---

## 10　开放问题

1. 非共享盘是否需要内建 `sync` step？（本计划假设共享 NFS）
2. `--class all` 是否允许在单节点上同时启动 GPU+CPU job？建议只用于开发机。
3. L4 SP 是否扩 per-conformer（仍建议 best-only）。
4. 最终保留 1000 是否改（F2 cap 契约）。
5. 权重/venv 路径。
6. CI 是否 gate V5。

---

*本计划以“GPU 任务不跑 CPU 计算、CPU 任务不占 GPU、两个 job 可独立重算”为硬约束。*
