# V5-L4 电子能口径（CREST GFN-FF → GFN2 tight → r²SCAN-3c）

- 状态：**已实现并实测（2026-12-08）**。L4 默认口径 = `conformer_generate` 用 CREST
  GFN-FF（CPU）做一次全搜索 + 6 kcal 预选，`conformer_search` 用 GFN2-xTB **tight**
  逐帧精修、按 **GFN2 电子能**排序，最低构象再跑 **ORCA r²SCAN-3c** 单点。
- 前身：`docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`（AvgFlow 64M GPU 生成 +
  HF-3c/GFN2-mRRHO 自由能口径）。AvgFlow 路径**代码保留**、可按配置切回，资产清单见
  [`V5_L4_AVGFLOW_ASSET_ARCHIVE.md`](V5_L4_AVGFLOW_ASSET_ARCHIVE.md)。
- 设计依据：`.v5_local/crest_gfnff_bench/HANDOFF.md`（GFN-FF 基准、实测单价与质量校验）
  与 `.v5_local/crest_gfnff_bench/{REPORT.md,summary.json,quality.json}`。
- 不改：`qc_asset.v1` 契约、F2 对 `conformer_search` 资产的消费方式、V4 S0–S4。

---

## 1　口径定义

```text
job A  conformer_generate   (CPU, resource_class=cpu, engine=crest)
  species.mapped_smiles
    → RDKit ETKDG + MMFF 单构象起始几何 (geometry.embed_species, seed=0xC0FFEE)
    → crest input.xyz -gff -T <nproc> --ewin 10          # GFN-FF 全搜索
    → crest_conformers.xyz（GFN-FF 已优化，按能量升序）
    → stereo gate（mirror rescue；accepted 带镜像坐标）
    → 6 kcal 预选（GFN-FF 能量窗口）
    → raw.xyz / accepted.xyz / stereo.jsonl / generation_manifest.json

job B  conformer_search     (CPU, engine=xtb)
  accepted.xyz（已过 stereo gate，不再重复 raw gate）
    → GFN2-xTB opt, opt_level=tight（逐帧，workers = cores_per_worker）
    → 无条件 post-opt stereo 复检（D8，pass rate <0.95 失败）
    → 对称性感知去重（重原子 RMSD < 0.5 Å，能量升序贪心）
    → 6 kcal 电子候选窗（GFN2 优化后）
    → retention_rule=electronic_energy_only：
         conformers.xyz = 保留候选，按 E_GFN2 升序（注释 E=hartree rel=kcal）
         best_conformer.xyz = candidates[0]（最低 GFN2 电子能）
    → 不做 HF-3c / mRRHO

job C  single_point        (CPU, engine=orca)
  best_conformer.xyz → ORCA r2SCAN-3c SP（DefGrid3，气相）
```

**两层 6 kcal 窗口不要混**：生成端的 6 kcal 是 **GFN-FF 水平预选**（决定哪些帧进
GFN2，把 3832 帧裁到约 609 帧）；`conformer_search` 里的 6 kcal 是 **GFN2 优化之后**
的候选窗。预选必须做在生成端，因为 GFN-FF 能量在 CREST 输出里是免费信息，而 GFN2
逐帧精修是主要成本。

**为什么不能只取 GFN-FF top-1**：bench 实测（`quality.json`）row_035 产物 GFN-FF
排名第 1 的帧用 GFN2 重优化后比最低点高 **2.18 kcal/mol**；底物/产物的 GFN2 全局
极小分别位于 GFN-FF 第 5 / 第 3 名。因此口径固定为「整窗 GFN2 优化后再排序」。

---

## 2　与旧口径的差别

| 项 | 旧默认（AvgFlow 64M + 自由能） | 新默认（本档） |
|---|---|---|
| 生成引擎 | GPU：AvgFlow 64M，自适应到 256 stereo-valid 帧 | CPU：CREST GFN-FF，一次全搜索 + 6 kcal 预选 |
| 生成输入 | SMILES → 图模型（无起始几何） | RDKit 单构象 → CREST 搜索 |
| 生成量 | 自适应轮次，raw 上限 16384 | 由搜索决定（row_035 底物 3832 帧，6 kcal 内 609 帧） |
| CPU 精修 | GFN2 `normal` | GFN2 `tight` |
| 落选口径 | `free_energy_only`（HF-3c + GFN2-mRRHO） | `electronic_energy_only`（GFN2 电子能） |
| L4 排序单点 | HF-3c | **r²SCAN-3c / DefGrid3** |
| 系综内容 | 只有成功算出 G 的帧 | 6 kcal 内全部保留候选（F2 看到完整预组织流形） |
| 产率门禁 | accepted ≥256（GPU 内生） | 生成端 accepted ≥256（=CPU `min_accepted`） |
| GPU 依赖 | 有 | 无（全 CPU） |

保留的 AvgFlow 代码路径：`rph_core/utils/avgflow_interface.py`、
`scripts/v5/avgflow_generate.py`、`qc_jobs.run_conformer_generate` 的 `avgflow` 分支；
切回方法见 AvgFlow 档案 §8。

---

## 3　实现位置

| 位置 | 改动 |
|---|---|
| `rph_core/utils/qc_interface.py::CRESTInterface.run_conformer_ensemble` | 新增：`-gff`/`-gfn2` 全系综入口，返回 `crest_conformers.xyz`、命令行、wall time、日志与 `complete` 标志；显式传 `--chrg/--uhf`（XYZ 不编码净电荷），支持 `timeout_seconds`，超时输出按字节安全解码保留，脏路径自动在临时沙箱执行后 harvest 回来；旧 `run_conformer_search` 行为不变（V4 S1 不受影响） |
| `rph_core/v5/planning/conformer/crest_generate.py` | 新增：CREST GFN-FF 生成 job（preflight、RDKit 起始几何、按 attempt 建新目录、stereo gate、锚定 stereo 合法最小值的 6 kcal 预选、四文件 + manifest） |
| `rph_core/v5/planning/conformer/generate.py` | `run_conformer_generation` 引擎中立入口；`run_avgflow_generation` 保留为别名 |
| `rph_core/utils/qc_jobs.py::run_conformer_generate` | 按 `options.engine` 分派 `crest` / `avgflow`；未知引擎失败（`unsupported_engine`） |
| `rph_core/v5/planning/conformer/refine.py` | `retention_rule` 分支；`electronic_energy_only` 写 `conformers.xyz` + `best_conformer.xyz`、D8 断言、evidence；旧 `free_energy_only` 路径字段不变 |
| `rph_core/v5/planning/executor.py` | 生成证据改为引擎如实标注（不再写死 `avgflow 64M`）；失败时保留 `crest.out` 等诊断 |
| `rph_core/v5/planning/profiles.py` | `expected_evidence[conformer_search].retention_rule` 从 job spec 推导（切回纯配置改动） |
| `config/defaults.yaml` | L4 两个 job + `single_point` 的默认值（见 §4） |
| `tests/test_v5_crest_generation.py` | 新增：`-gff` 命令行、四文件契约、6 kcal 预选、低产率失败、电子能分支、旧口径仍需 thermo、未知口径失败 |

### 产物与 evidence

- 生成端 `generation_manifest.json`：`engine=crest`、`method/method_key/method_flag`、命令、
  `attempt`、`charge/multiplicity`、`nproc/timeout_seconds`、`ewin_kcal`、
  `preselect_window_kcal`、`selection_reference_kcal`、`n_frames`、`n_stereo_accepted`、
  `n_accepted`、`n_mirrored_rescued`、`raw_sha256`、`accepted_sha256`、
  `input_xyz_sha256`、`energy_source`（frame comments / crest.energies_relative）、
  `energies_hartree`（只有绝对能量可读时才写，否则 `null`）、`relative_energies_kcal`、
  `stereo_accepted_relative_energies_kcal`、`wall_s`、`crest_wall_s`、`preflight`。
- 生成失败语义：CREST 超时/非零退出 → `crest_search_incomplete`（partial 系综只作诊断，
  不写 `complete=true` 的 manifest）；重试使用 `crest/attempt_NN/` 新目录，不复用旧输出。
- CPU 端 `evidence.conformer_ensemble`：`retention_rule=electronic_energy_only`、
  `energy_basis=gfn2_electronic`、`selection_basis=E_GFN2_electronic`、
  `energy_method=GFN2-xTB`、`n_conformers`（= 保留候选数）、`retention_policy`；
  `thermochemistry.status="skipped"`、`thermo_status="skipped"`、
  `energy_source="GFN2-xTB optimized electronic energy"`。
- CPU 端 stereo 证据区分两步：`n_accepted`/`n_rejected` 是 **stereo gate** 计数（来自
  generation manifest），`n_window_accepted` 才是 6 kcal 窗口后的帧数，`stereo_source`
  标明来源；`raw_gate_stage` 按生成引擎写成 `cpu`（CREST）或 `gpu`（AvgFlow），不再按
  `prefiltered` 一刀切。
- `best_conformer.xyz` 的注释形如 `E=<hartree> rel=0.000000 conf=conf_0003`，与旧口径
  的注释格式兼容（F2 只读几何与能量表）。

---

## 4　配置摘要（`config/defaults.yaml` → `v5.levels.L4`）

```yaml
profile_id: v5_L4_crest_gfnff_gfn2_r2scan3c_v1

jobs:
  conformer_generate:            # CPU
    engine: crest
    resource_class: cpu
    method: GFN-FF
    energy_window_kcal: 10.0     # --ewin（搜索窗）
    parameters:
      ewin_kcal: 10.0
      preselect_window_kcal: 6.0 # GFN-FF 6 kcal → accepted.xyz
      target_accepted: 256       # 硬下限（= CPU min_accepted）
      max_atoms_exclusive: 100
      search_mode: null          # CREST 默认 iMTD-GC
      additional_flags: ""
      seed: 12648430             # geometry.DEFAULT_SEED (0xC0FFEE)
      stereo: {require_explicit: true, rescue_global_mirror: true,
               exclude_nitrogen_centres: true}

  conformer_search:              # CPU
    engine: xtb
    method: GFN2-xTB
    retention_rule: electronic_energy_only
    energy_window_kcal: 6.0
    parameters:
      relaxation: {opt_level: tight, retry_cycles: 500,
                   per_conformer_timeout_seconds: 600, max_failure_fraction: 0.05}
      retention: {energy_window_kcal: 6.0, rmsd_threshold_A: 0.5,
                  max_retained: 1000, min_retained: 20}
      selection: {basis: E_GFN2_electronic}
      thermochemistry: {enabled: false, ...}   # 块保留：切回自由能口径只改开关

  single_point:                  # CPU，L4 排序单点
    engine: orca
    method: r2SCAN-3c
    grid: DefGrid3
```

切回自由能口径（纯配置）：`conformer_search.retention_rule: free_energy_only` +
`parameters.relaxation.opt_level: normal` + `parameters.thermochemistry.enabled: true` +
`single_point.method: HF-3c`（并清空 `grid`）。切回 AvgFlow 生成见 AvgFlow 档案 §8。

---

## 5　门禁与失败语义

| 情况 | 结果 |
|---|---|
| mapped SMILES 缺手性/E-Z、多片段、元素白名单外、原子数 ≥100 | 生成 job `failed`（preflight），不跑 CREST |
| CREST 无 `crest_conformers.xyz` | `crest_search_failed`，保留 `crest.out`/`crest.err` |
| `crest_conformers.xyz` 损坏/截断 | `crest_ensemble_unreadable`（解析错误翻译成 typed failure，不裸抛 `StereoError`） |
| CREST 超时 / 非零退出 | `crest_search_incomplete`（partial 系综保留在 `crest/attempt_NN/` 作诊断） |
| 6 kcal 内 stereo-valid 帧 < `target_accepted` | `low_stereo_yield`（manifest `complete=false`，诊断保留） |
| GFN2 批失败率 > `max_failure_fraction` | `relaxation_failed` |
| post-opt stereo pass rate <0.95 | `post_opt_stereo_failure` |
| GFN2 6 kcal 内候选 < `min_retained` | `insufficient_candidates` |
| `retention_rule=free_energy_only` 且 thermo 关闭 | `thermochemistry_disabled`（旧语义保留） |
| 未知 `retention_rule` / 未知生成引擎 | `unsupported_retention_rule` / `unsupported_engine` |

没有任何路径会在 `conformer_search` 里回退到另一种生成引擎；生成引擎只由配置决定。

---

## 6　实测：`sp_row_035_1` 底物（68 原子，气相）

> 完整运行产物在 `.v5_local/l4_electronic_bench/`（gitignored）；本节只摘录与本口径
> 相关的耗时与质量证据，换数据集时的逐物种结果仍以本地报告为准。

基线：旧口径同一物种的 CREST **GFN2** 搜索（`crest input.xyz -gfn2 -T 10 --ewin 10`），
10 核，墙钟 **47 603.6 s = 13.22 h**（来源
`.v5_local/crest_gfnff_bench/BASELINE.json`，由旧 L4 work 目录文件时间戳实测；
旧 L4 的 HF-3c 单点未记录耗时，按 bench 单价 11.7 s @10 核 可忽略）。

新口径实测（10 核 LSF；生成与精修分两个 job 提交，第二个 job 以 `--resume` 复用生成资产）：

| 阶段 | 墙钟 |
|---|---:|
| CREST GFN-FF 生成（`crest_wall_s`） | 1832.3 s |
| GFN2-xTB tight 精修（585 帧 × 10 路并行） | 2644.2 s |
| 去重 / 选窗 / IO | 6.6 s |
| 搜索 job 合计 | 2650.8 s |
| ORCA r²SCAN-3c 单点 | 103.3 s |
| **合计（三个 job wall 之和）** | **4593.5 s = 1.28 h** |
| **加速比（旧/新）** | **10.36×** |

两次 LSF 提交的实际墙钟合计 4595.0 s，与口径合计一致（resume 调度开销 <2 s）。
第一次提交中两次 `conformer_search` 尝试因「进程运行期间修改了 `contracts.py`、进程内仍是旧模块」
瞬间失败（约 0 s），已在 resume 中重跑，不计入上表。

集合与质量：

| 项 | 数值 |
|---|---:|
| CREST GFN-FF 全集合 | 3790 帧 |
| stereo gate 通过 | 3790（100%；无镜像救援） |
| 6 kcal 预选（`accepted.xyz`） | 585 帧 |
| GFN2 精修成功 | 585（失败 0；post-opt stereo pass rate 1.0） |
| GFN2 6 kcal 内去重盆地 | 194 |
| 最终系综（F2 输入） | 192 帧 |
| 新口径最低 GFN2 电子能 | -89.43150599 Eh |
| 基线最低 GFN2 电子能 | -89.43151195 Eh |
| 能量差 | **+0.0037 kcal/mol** |
| 最优几何 vs 基线最优几何（重原子 RMSD） | **0.0195 Å**（同一盆地） |
| 最优构象在 GFN-FF 集合中的排名 | 第 3 / 3790（0.49 kcal/mol） |
| 最低构象的 ORCA r²SCAN-3c | -1545.52358454 Eh |

**与 HANDOFF 估算的偏差**：HANDOFF 预计 GFN2 精修 12.5 min（609 帧 × 12.3 s CPU / 10 核），
实测 44 min（585 帧）。原因是那个单价只在少数接近最低点的帧上测过；6 kcal 窗口里包含大量
高能/张力构象，`tight` ANC 优化步数明显更多（单帧 wall 可达 30 s 以上）。所以底物单侧总时间是
**1.28 h** 而不是估算的 0.87 h；相对 13.22 h 基线的加速比仍为 **10.4×**。完整分阶段数据与
运行备注见 `.v5_local/l4_electronic_bench/REPORT.md` 与 `bench.json`。

---

## 6.5　与 V5.1 计划的关系

`docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md` §2.6 把「生产默认引擎改为 CREST/GFN-FF」列为待签核项；
本档的实测与默认配置即为该 Wave-0 的落地：

- 已落地：CREST/GFN-FF 采样（`--ewin 10`）、stereo gate + GFN-FF 6 kcal 预选（锚定 stereo
  合法最小值）、全窗 GFN2 `tight` 精修、按 GFN2 电子能排序、最低构象 r²SCAN-3c、取消
  HF-3c/mRRHO。
- 尚未实现（V5.1 P1，不阻塞当前默认）：精修前的结构多样性 / 反应中心几何筛选与**自适应
  精修预算**（64/128/256/512…，连续两批最低能变化 <0.3 kcal/mol 终止）。当前实现是
  「固定全窗精修」，在这一个 68 原子分子上是 585 帧 / 44 min；V5.1 的 128–256 预算会
  进一步压缩这一段，但需要单独的覆盖度与收敛诊断。
- 两段式 job 结构保留（`conformer_generate` = CREST GFN-FF，`conformer_search` = GFN2 精修），
  与 §2.6 的「保留配置开关以便 A/B」一致；AvgFlow 作为可选后端完整保留。

---

## 7　风险与取舍

1. **丢熵项**：`electronic_energy_only` 不计算 mRRHO 熵项；298 K 下熵项可达数 kcal，
   而该底物 GFN2 前 5 个构象电子能差 <0.1 kcal —— 电子能最优 ≠ 自由能最优。这是用户
   明确选择的口径；需要熵项时切回 `free_energy_only`（代码路径仍在）。
2. **6 kcal 预选截断**：底物 609/3832 = 16% 的 GFN-FF 集合进入 GFN2；理论上存在
   「GFN-FF >6 kcal、GFN2 <6 kcal」的构象被漏掉。三例实测的 GFN2 全局极小都在
   GFN-FF 6 kcal 内（第 5/1/3 名），但换数据集前应抽查。
3. **r²SCAN-3c 放在 GFN2 几何上**：几何层级不匹配（键长差 0.02–0.05 Å），张力体系可能
   有 1–3 kcal 系统偏差；同一流程内部自洽，但不要与「B97-3c OPT 后 r²SCAN-3c」的老数据
   直接混用。
4. **GFN-FF 适用性**：Si / N-oxide / 张力环只在这一个分子上验证过（`quality.json`）；
   换数据集前建议抽 8–10 个 row 做「最低构象 + 能量」对比。
5. **CREST 无逐轮 checkpoint/resume**：生成 job 中途崩溃需要整段重跑（CREST 自己写
   `crest_0.mdrestart`，但当前适配器不从中恢复）；AvgFlow 的逐轮 resume 不适用于此路径。
6. **生成端产率语义变了**：`n_accepted` 同时受 stereo gate 与 6 kcal 窗口约束，
   `n_mirrored_rescued` 仍按 stereo gate 统计；证据里同时记录
   `n_frames`/`n_stereo_accepted`/`n_accepted`，避免把窗口裁掉误读成产率。

---

## 8　验证命令

```bash
python -m py_compile rph_core/v5/planning/conformer/refine.py \
  rph_core/v5/planning/conformer/crest_generate.py rph_core/utils/qc_jobs.py
python scripts/ci/check_imports.py rph_core
pytest -q tests/test_v5_l4_two_jobs.py tests/test_v5_l4_real_mocked.py \
  tests/test_v5_crest_generation.py tests/test_v5_planning.py \
  tests/test_v5_stereo_postopt.py tests/test_v5_conformer_ensemble.py \
  tests/test_v5_thermo_ensemble.py tests/test_v5_stereo_filter.py
```

复现 benchmark：

```bash
# 规划（只跑底物：bench_config 里 conformer_roles=["active_species"]）
.venv/bin/python bin/rph-c plan --level L4 \
  --graph .v5_local/l4_electronic_bench/graph/reaction_graph.v1.json \
  --out .v5_local/l4_electronic_bench/plan \
  --config .v5_local/l4_electronic_bench/bench_config.yaml

# 10 核 LSF 单节点执行（真实 QC）
source /etc/profile.d/openlava.sh
bsub -q normal -n 10 -J l4_ebench \
  -o "$PWD/.v5_local/l4_electronic_bench/logs/lsf.out" \
  -e "$PWD/.v5_local/l4_electronic_bench/logs/lsf.err" \
  /bin/bash "$PWD/.v5_local/l4_electronic_bench/run_l4.sh"
```

---

## 9　参考

- `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md`：AvgFlow 前身设计（历史）
- `docs/V5_L4_AVGFLOW_ASSET_ARCHIVE.md`：AvgFlow 资产归档与切回方案
- `.v5_local/crest_gfnff_bench/HANDOFF.md`：GFN-FF 基准规格与验收数据
- `.v5_local/crest_gfnff_bench/REPORT.md`、`summary.json`、`quality.json`：GFN2↔GFN-FF
  墙钟、阶段分解与「GFN2 全局极小在 GFN-FF 集合中的位置」
