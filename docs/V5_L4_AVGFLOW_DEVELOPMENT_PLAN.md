# V5-L4 AvgFlow 开发计划

- 版本：v1.0（2026-12-06）
- 状态：已冻结设计，待实现
- 范围：V5 stage 1 的 L4 `conformer_search`；用 AvgFlow 64M 替换 CREST，含 6 kcal 电子窗与 HF-3c + xTB mRRHO 热化学层
- 对应设计：[`V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`](V5_L4_AVGFLOW_WORKFLOW_DESIGN.md)
- 不改：V4 S0–S4、`qc_asset.v1` 契约、F2 对 `conformers.xyz` 的读取方式

---

## 1　目标与非目标

### 1.1 目标

1. L4 的构象搜索完全由 AvgFlow 承担，**运行期零 CREST 调用**。
2. 每个 species 固定 **4096 个原始种子**，生成、立体过滤、GFN2 精修、6 kcal 截断、去重、热化学、选 best 全部可恢复、可审计。
3. 输出与现有 V5 契约兼容：
   - `conformers.xyz` / `conformers.energies`：GFN2 电子能、6 kcal、升序、≤1000 帧，F2 直接可读；
   - `thermo.json`：HF-3c + xTB mRRHO 自由能、Boltzmann 布居、G_conf；
   - `best_conformer.xyz`：热化学完整时 G-min，否则电子最低；
   - `qc_asset` evidence 增加 `thermochemistry` 块。
4. 失败可见：GPU/原子数/立体化学/产率/热化学失败都有明确状态与原因，不静默降级、不回退 CREST。
5. 成本可控：68 原子 `top100` 热化学约 1.5–1.8 h/物种（20 物理核，含生成与精修）。

### 1.2 非目标

- 不改 V4 的 S0–S4 行为、`FidelityProfile`、`RefinementEngine`。
- 不引入新的 `job_type`；仍用 `conformer_search` + `single_point`。
- 不实现 per-conformer `single_point` 展开（`ranked_retained_conformers` 仍是 best-only）。
- 不把 F2 的 `relative_energy_*` 改成自由能（`thermo.json` 做 sidecar）。
- 不做 AvgFlow 微调/重训；手性/E-Z 的根因修复留作后续研究。
- 不把 3.1 GB 权重或 `.ds_scratch` 产物提交进公开仓库。

---

## 2　已冻结的决策

| 编号 | 决策 |
|---|---|
| D1 | 纯 AvgFlow，不保留 CREST 回退；`fallback_engine: null` |
| D2 | 每 species 4096 个**原始帧**；`budget_mode: raw`（另留 `accepted` 开关） |
| D3 | Stage 4 电子窗 **6.0 kcal**；dedup 后按能量升序、截断 1000 |
| D4 | Stage 5 热化学：HF-3c SP + xTB GFN2 `--bhess --enso`；默认 `top100`，可切 `all`（cap 1000） |
| D5 | **只考虑有自由能的帧**：`conformers.xyz` = 成功算出 G 的 thermo pool（`top100` 或 `all`），按 G 升序、注释写 G_total；其余帧丢弃；`best_conformer.xyz` = G-min；成功 G 帧 <20 → failed |
| D6 | 立体化学过滤在 GFN2 opt 之前；目标中心排除 N；整体镜像救援；局部反转/E/Z 错误丢弃 |
| D7 | 原子序：传 `mapped_smiles`，自研 launcher 直接写 XYZ，零回映 |
| D8 | 质量分级：accepted <128 failed；128–511 `low_yield`；≥512 normal |
| D9 | 热化学失败默认 `defer`：保留电子系综 + `thermo_incomplete`；不阻断 L4 资产 |
| D10 | 所有外部 QC 仍走 `qc_jobs.py` / 现有接口；AvgFlow 生成走 `utils/avgflow_interface.py` 子进程边界 |

---

## 3　架构与模块边界

```text
┌────────────────────────────────────────────────────────────────────┐
│ rph_core/v5/planning/executor.py                                   │
│   _run_conformer_search: engine == "avgflow" → conformer.avgflow   │
│                          engine == "crest"   → qc_jobs (legacy)    │
└───────────────┬────────────────────────────────────────────────────┘
                │
┌───────────────▼────────────────────────────────────────────────────┐
│ rph_core/v5/planning/conformer/avgflow.py                          │
│   run_avgflow_conformer_search(...) -> JobOutcome                  │
│   stages: preflight → generate → stereo → GFN2 opt → dedup →       │
│           select 6 kcal → thermo → best → evidence                │
│   checkpoint: preflight.json / round_*/ / opt/ / thermo.json       │
└───────┬───────────────────┬───────────────────┬────────────────────┘
        │                   │                   │
┌───────▼────────┐  ┌───────▼────────┐  ┌───────▼──────────────┐
│ utils/         │  │ utils/qc_jobs  │  │ utils/               │
│ avgflow_       │  │ run_xtb_       │  │ conformer_ensemble   │
│ interface.py   │  │ ensemble       │  │ stereo_filter        │
│ (subprocess)   │  │ (XTBRunner)    │  │ thermo_ensemble      │
└───────┬────────┘  └───────┬────────┘  └──────────────────────┘
        │                   │
┌───────▼────────┐  ┌───────▼────────┐
│ scripts/v5/    │  │ xtb 6.7.1      │
│ avgflow_       │  │ ORCA 6.1.1     │
│ generate.py    │  │ (HF-3c SP)     │
│ (avgflow venv) │  └────────────────┘
└────────────────┘
```

### 3.1 新增/修改文件

| 文件 | 动作 | 职责 |
|---|---|---|
| `scripts/v5/avgflow_generate.py` | 新增 | 在 avgflow venv 中运行；一次加载 checkpoint、批量 species、写 `raw.xyz` + `generation_manifest.json`；不 import 到主环境 |
| `rph_core/utils/avgflow_interface.py` | 新增 | 主环境子进程边界：resolve python/repo/ckpt、GPU preflight、请求/响应、退出码、哈希、超时 |
| `rph_core/utils/qc_jobs.py` | 修改 | 新增 `run_xtb_ensemble(mode="sp"|"opt")`；`run_single_point` 保持 ORCA-only；CREST 包装保留 |
| `rph_core/utils/xtb_runner.py` | 修改 | 补 `single_point`（`--sp`）原语；每帧独立 work_dir；`--cycles` 透传；默认行为不变 |
| `rph_core/utils/stereo_filter.py` | 新增 | 目标中心/E-Z 提取、逐帧 3D 判定、整体镜像救援、统计 |
| `rph_core/utils/conformer_ensemble.py` | 新增 | 纯函数：能量窗、对称感知 RMSD 去重、排序、多帧 XYZ / energies 写出 |
| `rph_core/utils/thermo_ensemble.py` | 新增 | 热化学池选择、HF-3c/mRRHO 批次编排、G/布居/G_conf、`thermo.json` |
| `rph_core/v5/planning/conformer/__init__.py`、`avgflow.py` | 新增 | 六阶段编排、checkpoint、evidence、失败策略 |
| `rph_core/v5/planning/executor.py` | 修改 | engine 分派；`engine_version` 取 obligation；补 evidence |
| `rph_core/v5/planning/profiles.py` | 修改 | L4 profile id/描述；`parameters` 进 `_JOB_SPEC_FIELDS`；`conformer_roles` 的 L4 守卫 |
| `rph_core/v5/planning/obligations.py` | 修改 | `parameters` 进 `_JOB_SPEC_CACHE_FIELDS` |
| `rph_core/v5/contracts.py` | 修改 | `LEVEL_DESCRIPTIONS["L4"]` 改为 AvgFlow + HF-3c + active_species/product |
| `config/defaults.yaml` | 修改 | `v5.avgflow`、`v5.engine_versions.avgflow`、L4 job、资源 |
| `.github/workflows/ci.yml` | 修改 | 新增 V5 contract/unit 测试 step |
| `tests/test_v5_*.py` | 新增/修改 | 见 §6 |
| `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`、`docs/v5_audit/C_gap.md` | 修改 | L4 口径去 CREST 化 |

### 3.2 模块依赖规则

- `rph_core/v5/planning/conformer/avgflow.py` 可以 import `utils.*`，但**不得** import `jax`/`flax`/`avgflow`。
- `avgflow_interface.py` 只做 subprocess + 文件/JSON 解析，不 import RDKit 以外的重型依赖；不 import `rph_core.v5`。
- `conformer_ensemble.py`、`stereo_filter.py`、`thermo_ensemble.py` 是纯函数/纯数据模块，不启动子进程，单测可直接覆盖。
- 所有外部 QC 走 `qc_jobs.py`；`executor.py` 不新增 `subprocess.run`。

---

## 4　接口与数据契约

### 4.1 `avgflow_interface.py`

```python
@dataclass(frozen=True)
class AvgFlowSpec:
    python_exe: Path          # avgflow venv python
    launcher: Path            # scripts/v5/avgflow_generate.py
    repo: Path                # avgflow 源码仓库
    checkpoint: Path          # avgflow_64m.pkl
    generation_config: Path   # avgflow_64m_gen.yaml
    n_steps: int = 100
    solver: str = "euler"
    t_schedule: str = "uniform"
    batch_size: int = 64
    batch_fallbacks: tuple[int, ...] = (32, 16)
    max_atoms: int = 200
    timeout_s: int = 5400
    device: str = "gpu"

@dataclass(frozen=True)
class AvgFlowRequest:
    species_id: str
    mapped_smiles: str
    n_frames: int
    job_seed: int
    np_seed: int

@dataclass(frozen=True)
class AvgFlowEnsemble:
    species_id: str
    raw_xyz: Path
    manifest: dict
    n_frames: int
    symbols: tuple[str, ...]
    wall_s: float

class AvgFlowError(RuntimeError):
    code: int      # 10 no_gpu, 11 oom, 12 atom_count, 13 checkpoint
    reason: str
    log: Path
```

- `preflight(spec, requests)`：检查 python/repo/ckpt 存在、sha256、`natoms <= max_atoms`、元素白名单、单片段；GPU 检查在 launcher 里做。
- `run(requests, work_dir)`：**一次** subprocess 处理一个 species 的 4096 帧；返回 `AvgFlowEnsemble`；stdout/stderr 落 `avgflow.log`。
- 失败：抛 `AvgFlowError`，由 V5 编排层转 `JobOutcome(status="failed")`。

### 4.2 launcher 契约

```text
python scripts/v5/avgflow_generate.py \
  --request <work_dir>/gen_request.json \
  --repo /path/to/avgflow \
  --config /path/to/avgflow_64m_gen.yaml \
  --output-dir <work_dir>

输入 JSON:
{"species": [{"species_id":"sp_...", "mapped_smiles":"...", "n_frames":4096,
              "job_seed":123, "np_seed":456, "natoms":68}], ...}
输出:
<work_dir>/raw.xyz
<work_dir>/generation_manifest.json   # atom_order.symbols + hash / ckpt_sha256 / seeds / rounds / complete
```

退出码：10 无 GPU；11 OOM；12 原子数超限；13 权重/哈希不符；0 成功。

manifest 必含：

```json
{
  "schema_version": "avgflow_ensemble.v1",
  "species_id": "sp_row_034_1",
  "mapped_smiles": "...",
  "atom_order": {"contract": "AddHs(RemoveHs(MolFromSmiles(mapped_smiles)))",
                 "n_atoms": 68, "n_heavy": 31,
                 "symbols": ["O","N","C","..."], "symbols_sha256": "sha256:..."},
  "model": {"ckpt_basename": "avgflow_64m.pkl", "ckpt_sha256": "sha256:...",
            "n_params": 63978978, "use_ema": true, "max_n_used": 68},
  "sampling": {"n_steps": 100, "solver": "euler", "t_schedule": "uniform",
               "batch_size": 64, "job_seed": 123, "np_seed": 456,
               "rounds": [{"round": 0, "n": 2048, "wall_s": 630.1}]},
  "jax": {"version": "0.5.0", "backend": "gpu", "devices": ["cuda:0"]},
  "n_frames": 4096,
  "wall_seconds": 1270.0,
  "complete": true
}
```

### 4.3 `conformer_ensemble.py`

```python
@dataclass(frozen=True)
class ConformerRecord:
    conf_id: str              # conf_000000
    xyz: Path                 # GFN2 优化后单帧
    energy_hartree: float
    round_index: int
    source_index: int

def apply_energy_window(records, window_kcal: float) -> list[ConformerRecord]
def deduplicate(records, rmsd_threshold_A: float, max_keep: int) -> list[ConformerRecord]
def write_ensemble_xyz(records, path: Path) -> None
def write_energies(records, path: Path) -> None
```

- `deduplicate`：能量升序贪心；重原子、`rdMolAlign.GetBestRMS`（对称感知）；距离矩阵预筛。
- `write_ensemble_xyz`：注释行 `"{E:.8f}  E(GFN2-xTB)  conf={id}"`，第一个 token 是 hartree。
- `max_keep=1000`；`n_conformers` 写实际写入数。

### 4.4 `stereo_filter.py`

```python
@dataclass(frozen=True)
class StereoTarget:
    centres: tuple[int, ...]          # map numbers, 排除 N
    ez_bonds: tuple[tuple[int, str], ...]

@dataclass(frozen=True)
class FrameStereo:
    ok: bool
    mirrored: bool
    n_centres: int
    n_inverted: int
    ez_ok: bool
    reason: str | None

def extract_target(mapped_smiles: str) -> StereoTarget
def classify_frame(template_mol, xyz: Path, target: StereoTarget) -> FrameStereo
def filter_frames(template_mol, xyz: Path, target: StereoTarget) -> tuple[Path, dict]
```

- `classify_frame`：`AssignStereochemistryFrom3D` → `FindPotentialStereo(cleanIt=True)`；只比较目标集合。
- 不匹配先整体镜像（x→−x）再判；通过则保留镜像帧。
- 输出 `accepted.xyz` + `stereo.jsonl` + `yield`。

### 4.5 `thermo_ensemble.py`

```python
@dataclass(frozen=True)
class ThermoRecord:
    conf_id: str
    e_hf3c_hartree: float
    g_rrho_hartree: float
    n_imag: int
    status: str

def select_pool(records, scope: str, max_pool: int) -> list[ConformerRecord]
def build_thermo(records, temperature_k: float) -> dict   # 写 thermo.json 的 payload
```

- `top100`：按 GFN2 能量取前 100；不足取全部。
- `all`：6 kcal 内全部；`max_pool` 封顶。
- `G = E_HF3c + G_RRHO`；`calculate_ensemble_thermodynamics` 复用 `ensemble_thermo.py`。
- `status`：`complete | incomplete`；失败项带 reason。

### 4.6 资产 evidence

```json
"conformer_ensemble": {
  "geometry_file": "work/jobs/<id>/conformers.xyz",
  "energy_file": "work/jobs/<id>/conformers.energies",
  "energy_method": "HF-3c + GFN2-xTB mRRHO",
  "energy_basis": "hf3c_plus_mrrho",
  "n_conformers": 100, "n_seeds_raw": 4096, "n_accepted_stereo": 4096,
  "n_optimized": 4096, "n_unique_basins": 640, "n_retained": 100,
  "retention_policy": "free_energy_only; window=6.0 kcal/mol; rmsd=0.5 A; thermo_pool=top100",
  "atom_order": "identity", "quality_tier": "normal"
},
"thermochemistry": {
  "enabled": true, "scope": "top100", "status": "complete",
  "electronic_method": "HF-3c", "thermo_method": "GFN2-xTB SPH+mRRHO",
  "ranking_formula": "E_HF3c + G_RRHO", "temperature_k": 298.15,
  "n_pool": 100, "n_hf3c_ok": 100, "n_mrrho_ok": 98, "n_rejected": 2,
  "best_thermo": "conf_000001", "best_electronic": "conf_000001",
  "best_geometry_source": "thermo"
}
```

---

## 5　配置契约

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
    max_atoms: 200
    timeout_seconds: 5400
    gpu_lease_seconds: 3600
    fallback_engine: null

  engine_versions:
    avgflow: "64M (ICML 2025)"

  resources:
    xtb_ensemble_workers: 20
    gpu_devices: 1

  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      description: >-
        AvgFlow 64M conformer generation + GFN2-xTB relaxation/ranking +
        HF-3c single-point reference; 6 kcal electronic ensemble + optional
        HF-3c/xTB-mRRHO free-energy layer
      conformer_roles: ["active_species", "product"]
      jobs:
        conformer_search:
          engine: avgflow
          task: conformer_search
          method: GFN2-xTB
          solvent: ""
          solvent_model: ALPB
          energy_window_kcal: 6.0
          retention_rule: electronic_energy_only
          deduplicate: true
          parameters:
            generation:
              budget_mode: raw          # raw | accepted
              n_seeds_raw: 4096
              round_raw_size: 2048
              max_raw_conformers: 4096
              early_abort_frames: 256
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
              scope: top100             # top100 | all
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
                best_geometry: thermo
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

**缓存键**：`parameters` 必须同时加入 `profiles.py:147-171` 的 `_JOB_SPEC_FIELDS` 与 `obligations.py:47-69` 的 `_JOB_SPEC_CACHE_FIELDS`；`profile_id` 改名会让旧 CREST L4 资产不复用（预期）。

---

## 6　工作分解（WBS）

估算单位：人日；含编码、单测、文档，不含等待 GPU/ORCA 的墙钟。

### Phase 0　契约冻结与脚手架（0.5–1 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P0-1 | 冻结 §2 决策；更新契约文档 L4 口径 | 文档 diff | — |
| P0-2 | 加配置骨架（profile id、`v5.avgflow`、L4 parameters） | `config/defaults.yaml` | P0-1 |
| P0-3 | 建空模块与测试文件；CI 暂不启用 | 目录/空壳 | P0-1 |
| P0-4 | 记录工作树现状（3 个未提交文件）与合并顺序 | 交接 note | — |

**Gate G0**：决策/接口/配置评审通过；不改变现有测试结果。

### Phase 1　AvgFlow adapter + launcher（2–3 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P1-1 | `scripts/v5/avgflow_generate.py`：load ckpt once、每 species graphdef/merge、2×2048、raw XYZ + manifest、resume、exit codes | launcher | P0 |
| P1-2 | `utils/avgflow_interface.py`：spec/request、preflight、subprocess、manifest 解析、符号表断言 | adapter | P1-1 |
| P1-3 | 单测：mock subprocess、坏 manifest、exit 10–13、原子序不匹配 | tests | P1-2 |
| P1-4 | 真实 GPU 冒烟：1 species × 256 帧；两次同 seed 对比 | 报告/日志 | P1-2 |
| P1-5 | atom-order 实测：真实 species，键长反证；记录 `symbols_sha256` | 报告 | P1-4 |

**Gate G1**：256 帧生成成功；原子序 = `AddHs(mapped)`；manifest 齐；GPU 缺失时 exit 10；同样 seed 能量/坐标可复现（或记录 `deterministic:false`）。

### Phase 2　立体过滤 + GFN2 + 6 kcal + 证据（2–3 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P2-1 | `utils/stereo_filter.py`：目标提取、逐帧判定、镜像救援、统计 | module | P1 |
| P2-2 | `utils/conformer_ensemble.py`：6 kcal 窗、对称 RMSD dedup、排序、XYZ/energies | module | P1 |
| P2-3 | `qc_jobs.run_xtb_ensemble` + `xtb_runner` `--sp`/`--cycles`/独立 work_dir | module | P0 |
| P2-4 | `v5/planning/conformer/avgflow.py`：preflight→generate→stereo→opt→dedup→select→evidence；checkpoint | orchestrator | P2-1/2/3 |
| P2-5 | executor 分派 + `engine_version` 修复 + `parameters` 白名单 | 代码 | P2-4 |
| P2-6 | 单测：stereo（mirror/partial/EZ/伪中心）、dedup、6 kcal、job_key 变、asset evidence | tests | P2-4 |
| P2-7 | 离线回放 13 物种（用已存 `.npy`，不跑 GPU）：accepted/yield/6 kcal/盆地/成本 | 回放报告 | P2-4 |

**Gate G2**：13 物种离线回放跑通；034_1 yield≈1、052_1≈0.79、039_1≈0.19；6 kcal 系综 ≤1000；全局最低盆地命中；无 CREST 调用。

### Phase 3　热化学层（1.5–2 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P3-1 | `qc_jobs` HF-3c SP 批量入口（复用 `run_single_point`，1 core/job） | module | P2-3 |
| P3-2 | `utils/thermo_ensemble.py`：pool（top100/all）、G、布居、G_conf、`thermo.json` | module | P3-1 |
| P3-3 | 集成 stage 4b：HF-3c + mRRHO、`n_imag` 重试/排除、defer/strict、best by G | 代码 | P3-2 |
| P3-4 | 单测：pool 选择、G/布居、失败/虚频、JSON schema、defer/strict | tests | P3-2 |
| P3-5 | 真实热化学冒烟：034_1 top100；核对 G-min/布居 | 报告 | P3-3 |

**Gate G3**：top100 热化学成功；`population_sum≈1`；`thermo.json` 通过 schema；失败率 ≤5%；best 几何来源正确；F2 无影响。

### Phase 4　端到端与 pilot（2–3 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P4-1 | `rph-c plan --level L4` / `run --real` 跑 row_039、row_051 | 资产/日志 | G3 |
| P4-2 | 与旧 CREST L4 对比：F2 特征、能量、盆地、成本 | 对比报告 | P4-1 |
| P4-3 | 13 物种 pilot（4096 raw；top100；3 个物种 `all`） | pilot 报告 | P4-1 |
| P4-4 | resume/kill 测试；无 GPU 失败路径；无 CREST 断言 | 报告 | P4-1 |
| P4-5 | 文档/CHANGELOG/profile id 收口 | docs | P4-1 |

**Gate G4**：row_039/051 L4 完成；`qc_asset` 校验通过；F2 `n_valid_conformers` 正常；无 CREST；单物种墙钟在预算内；pilot 失败物种有明确原因。

### Phase 5　加固与切换（1–2 d）

| ID | 任务 | 产出 | 依赖 |
|---|---|---|---|
| P5-1 | 批次 preflight gate：GPU/原子数/元素/立体化学；失败清单与覆盖率 | 代码/报告 | G4 |
| P5-2 | CI 增加 V5 测试 step | ci.yml | G4 |
| P5-3 | 性能调优：GPU batch、xTB 20 并发、ORCA scratch 清理 | 报告 | G4 |
| P5-4 | 发布包：配置示例、runbook、回滚说明 | docs | G4 |

**Gate G5**：CI 绿；11 条化学边 pilot 完成；L4 profile 切换为默认；回滚路径（profile id 切回 CREST）可用。

---

## 7　测试计划

### 7.1 单元/契约（CI 可跑，无 GPU/ORCA）

| 文件 | 覆盖 |
|---|---|
| `tests/test_v5_avgflow_adapter.py` | request/manifest、mock subprocess、exit 10–13、符号表不匹配 |
| `tests/test_v5_stereo_filter.py` | 目标提取、整体镜像、局部反转、E/Z、伪中心、排除 N |
| `tests/test_v5_conformer_ensemble.py` | 6 kcal 窗、对称 RMSD dedup、排序、XYZ/energies round-trip、cap 1000 |
| `tests/test_v5_thermo_ensemble.py` | top100/all、G=E_HF3c+G_RRHO、布居、G_conf、失败/虚频、defer/strict、JSON schema |
| `tests/test_v5_conformer_engines.py` | profile 解析、engine 分派、`parameters` 进 job_options、job_key 随 `n_seeds_raw`/checkpoint 变 |
| `tests/test_v5_l4_real_mocked.py` | `run_pending(kind="qc")` + monkeypatch `qc_jobs`；L4 资产、F2 读取、resume 幂等、`engine_version` |
| `tests/test_v5_planning.py` | 修 `:1778` 的 dry-run 假阳性；L4 计数/顺序不变 |

### 7.2 离线回放（不依赖 GPU，pilot 前必跑）

`scripts/v5/replay_avgflow_l4.py`：

```text
输入：13 物种的 .npy（8192×N×3）、bench_catalog.json、CREST L4 系综
步骤：立体过滤 → GFN2 opt（可复用已算结果）→ dedup → 6 kcal
     → top100/all 热化学（可配置跳过）→ 指标
输出：CSV/JSON：accepted、yield、6 kcal 数、盆地命中、G-min、成本
```

验收指标：

| 指标 | 门槛 |
|---|---|
| 全局最低盆地命中（RMSD<0.5 Å） | 13/13（低立体复杂度物种） |
| 034_1 CREST ≤1 kcal 盆地 | 12–13/13 |
| 039_1 CREST ≤1 kcal 盆地 | 5–6/6 |
| 6 kcal 唯一盆地数 | 20–1000 |
| top100 vs all 布居覆盖（3 物种） | ≥98% |
| 热化学成功/虚频 | ≥95%；最终 `n_imag=0` |
| F2 `preorganization_energy_kcal` 漂移 | ≤0.3 kcal |
| F2 `hit_ratio` 漂移 | ≤0.05 |
| F2 `relative_energy_span/mean` 漂移 | ≤15% |
| 自由能覆盖（`scope=all` 时） | `conformers.xyz` 每帧都有 G；`population_sum≈1` |
| `top100` 最终系综 | `conformers.xyz` 只含有 G 的 ≤100 帧；`n_valid≈100`；不接受电子能帧 |

### 7.3 真实冒烟（手动，非 CI）

1. GPU：1 species × 256 帧；exit codes；同 seed 复现。
2. L4：row_039、row_051 全流程；`rph-c resume` 中断恢复。
3. 热化学：034_1 top100；`all` 对照 3 物种。
4. 失败：无 GPU 机器；mRRHO 失败注入；accepted<128 注入。

### 7.4 CI

`.github/workflows/ci.yml` 增加 `v5-contract`：

```bash
pytest -q \
  tests/test_v5_contracts.py tests/test_v5_mechanism.py \
  tests/test_v5_planning.py tests/test_v5_features.py \
  tests/test_v5_ml.py tests/test_v5_m0_integration.py \
  tests/test_v5_avgflow_adapter.py tests/test_v5_stereo_filter.py \
  tests/test_v5_conformer_ensemble.py tests/test_v5_thermo_ensemble.py \
  tests/test_v5_conformer_engines.py tests/test_v5_l4_real_mocked.py
```

全部 mock/合成数据，不依赖 GPU/ORCA/xTB。

---

## 8　验收清单（Definition of Done）

- [ ] L4 `conformer_search` 在 `engine: avgflow` 下可完成：4096 raw → stereo → GFN2 → 6 kcal → dedup → thermo → best → asset。
- [ ] 运行期零 CREST 调用（代码 grep + 运行日志 + mock 断言）。
- [ ] `conformers.xyz` 被 F2 正确读取；`n_valid_conformers` / `relative_energy_*` 符合 6 kcal 语义。
- [ ] `thermo.json` schema 通过；`population_sum≈1`；`best_geometry_source` 正确。
- [ ] 原子序 = `AddHs(mapped)`；manifest `symbols` 断言通过。
- [ ] 立体过滤：034_1/003_1 yield≈1、052_1≈0.79、039_1≈0.19；无错误构型进入 accepted。
- [ ] GFN2 opt 失败率 ≤5%；mRRHO 虚频处理正确；热化学失败 ≤5%。
- [ ] 单物种 68 原子 top100 在 1.5–1.8 h 预算内（20 物理核）。
- [ ] 13 物种回放 + row_039/051 端到端报告归档。
- [ ] `pytest` 新增测试全绿；CI `v5-contract` step 绿。
- [ ] 文档/CHANGELOG/profile id/回滚说明更新。

---

## 9　风险登记

| ID | 风险 | 影响 | 缓解 |
|---|---|---|---|
| R1 | 本机 WSL 当前 `jax.devices()` 无 GPU；生产需 GPU | 生成无法跑 | preflight exit 10；GPU 机器上跑 pilot；不静默 CPU |
| R2 | AvgFlow 对 3 中心 + E/Z 物种产率仅 ~19% | accepted 少、低产率物种质量降级 | 128/512 分级；pilot 显式报告；必要时后续微调模型 |
| R3 | mRRHO 65 s/构象、all 很贵 | 批次墙钟超预算 | 默认 top100；all 仅 3 个 pilot 物种 |
| R4 | `parameters` 漏进两张白名单 | 静默丢参/缓存串味 | P2-5 单测；code review |
| R5 | F2 语义被误改 | 训练特征漂移 | `conformers.xyz` 保持电子能；thermo sidecar；契约测试 |
| R6 | ORCA/mRRHO 失败/虚频 | 热化学不完整 | defer + `thermo_incomplete`；`--cycles 500`；排除虚频 |
| R7 | 3.1 GB 权重/许可 | 公开仓库风险 | 权重不进 git；配置引用；manifest 只记 sha256 |
| R8 | 现有未提交改动（conformer_roles、IRC skeleton） | 合并冲突 | P0-4 记录；只加不删；分 hunk 合并 |
| R9 | 4096 raw vs accepted 口径歧义 | 成本/质量偏差 | 配置 `budget_mode`；pilot 报告写清 |
| R10 | HF-3c + GFN2 mRRHO 方法栈混合 | 绝对 G 无意义 | 只报相对 G；文档写死；不与 DFT 绝对值比较 |

---

## 10　排期（参考）

| 周 | 内容 | 里程碑 |
|---|---|---|
| W1 | P0 + P1（adapter/launcher） | G0/G1 |
| W2 | P2（stereo/GFN2/6 kcal/离线回放） | G2 |
| W3 | P3（热化学）+ P4（row_039/051） | G3/G4 |
| W4 | P4 pilot + P5（CI/加固/切换） | G4/G5 |

总计约 **9–14 人日**，日历 3–4 周（含 GPU/ORCA 等待与 pilot 分析）。

---

## 11　开放问题（开工前确认）

已确认：4096 raw、top100、034_1 不做 4608 特调、“有自由能就用自由能”（规则见 D5）。
仍待确认：L4 SP 是否扩 per-conformer、最终保留 1000、权重/venv 路径、`engine=avgflow` 是否进 ML 元数据、CI 是否 gate V5。

---

*本计划以“运行期零 CREST、契约零破坏、失败可见”为硬约束；任何偏离先改契约与测试，再改代码。*
