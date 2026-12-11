# V5-L4 电子能口径（ETKDGv3 + GFN-FF → GFN2 tight → r²SCAN-3c）

- 状态：**当前默认（2026-12-11 起）**。L4 默认口径 = `conformer_generate` 用 ETKDGv3
  种子库 + GFN-FF `tight` 松弛（CPU）生成构象 + 6 kcal 预选，`conformer_search` 用
  GFN2-xTB **tight** 逐帧精修、按 **GFN2 电子能**排序，最低构象再跑 **ORCA r²SCAN-3c**
  单点。
- 口径沿革：AvgFlow 64M GPU（HF-3c/GFN2-mRRHO 自由能）→ CREST GFN-FF（2026-12-08）
  → **ETKDGv3（2026-12-11，本档）**。前两代路径的代码与资产全部保留，切回是纯配置改动。
- 换引擎的原因：CREST GFN-FF iMTD-GC 在 138–139 原子硅保护底物上跑了 **23.4 h** 仍未
  完成（中间系综 4.4–5.1 万帧，`crest_search_incomplete`）；ETKDGv3 2000 seeds + GFN-FF
  在 **13–17 min** 内完成，最低 GFN-FF 能量落在 CREST 的同一能量区（§6.3）。
- 不改：`qc_asset.v1` 契约、F2 对 `conformer_search` 资产的消费方式、V4 S0–S4。
- 相关工作流文档：[`V5_L4_ETKDG_WORKFLOW.md`](V5_L4_ETKDG_WORKFLOW.md)（实现与验收细节）。

---

## 1　口径定义

```text
job A  conformer_generate   (CPU, resource_class=cpu, engine=etkdg)
  species.mapped_smiles
    → RDKit ETKDGv3 嵌入 num_conformers 个 seed
        enforceChirality=True, useRandomCoords=True, pruneRmsThresh=-1.0
        useSmallRingTorsions=False, useMacrocycleTorsions=False
    → xtb <seed>.xyz --gff --opt tight（逐 seed，workers 并行）
    → 每个成功 seed 一帧：raw.xyz（注释 E_GFNFF= rel_kcal= etkdg_index=）
    → 6 kcal 预选（锚定 GFN-FF 最小值）
        ├─ 窗口帧数 ≥ target_accepted(256)：accepted = 窗口内全部帧
        └─ 低产率：保留窗口帧 + 补足最低 fallback_frames(200) 帧，
                   manifest 记 preselect_fallback="lowest_n"
    → raw.xyz / accepted.xyz / stereo.jsonl / generation_manifest.json
       （stereo gate 关闭：ETKDG 在嵌入时即约束手性；manifest 记
         stereo_filtered=false、stereo_gate="disabled"、
         stereo_gate_reason="etkdg_enforces_chirality"）

job B  conformer_search     (CPU, engine=xtb)
  accepted.xyz（生成端已裁决，不再重复 raw gate）
    → GFN2-xTB opt, opt_level=tight（逐帧，workers = cores_per_worker）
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
GFN2）；`conformer_search` 里的 6 kcal 是 **GFN2 优化之后**的候选窗。预选必须做在生成端，
因为 GFN-FF 能量在 ETKDG 输出里是免费信息，而 GFN2 逐帧精修是主要成本。

**为什么不能只取 GFN-FF top-1**：bench 实测（`.v5_local/crest_gfnff_bench/quality.json`）
row_035 产物 GFN-FF 排名第 1 的帧用 GFN2 重优化后比最低点高 **2.18 kcal/mol**；底物/
产物的 GFN2 全局极小分别位于 GFN-FF 第 5 / 第 3 名。因此口径固定为「整窗 GFN2 优化后
再排序」，与生成引擎无关。

**低产率兜底**：单个 GFN-FF 塌陷帧会把 6 kcal 窗口锚在假象上（row_065 实际发生：
窗口只剩 5 帧，该帧 GFN2 后比正常帧高约 162 kcal）。生成端因此不立即失败：保留窗口帧、
补足最低 `fallback_frames` 帧并记 `low_yield`，交给 CPU 端 GFN2 窗口再裁决；
`conformer_search.stereo.min_accepted` 为 200 以容纳这个下限。

---

## 2　三代口径的差别

| 项 | AvgFlow 64M（旧） | CREST GFN-FF（12-08 起） | **ETKDGv3（当前默认）** |
|---|---|---|---|
| 生成引擎 | GPU 图模型，自适应轮次 | CPU iMTD-GC 全搜索（`--ewin 10`） | CPU ETKDGv3 嵌入 2000 seeds |
| 生成输入 | SMILES（无起始几何） | RDKit 单构象 → CREST 搜索 | SMILES → AddHs → 距离几何嵌入 |
| 预选 | 无（GPU 内生 stereo gate） | stereo gate + 6 kcal GFN-FF | 6 kcal GFN-FF（无 stereo gate） |
| 生成量 | raw 上限 16384 | 由搜索决定（实测 3.8–5.1 万帧） | 固定 2000 seeds → accepted 200–770 |
| 单物种生成耗时 | 分钟级（GPU） | 1.83 h（68 原子）/ >23 h 未完成（139 原子） | **13–17 min**（138–139 原子） |
| CPU 精修 | GFN2 `normal` | GFN2 `tight` | GFN2 `tight`（不变） |
| 落选口径 | `free_energy_only` | `electronic_energy_only` | `electronic_energy_only`（不变） |
| L4 排序单点 | HF-3c | r²SCAN-3c / DefGrid3 | r²SCAN-3c / DefGrid3（不变） |
| 立体化学保证 | GPU 内生 gate + 重抽 | CREST 后 stereo gate | **ETKDG 嵌入时强制**，gate 关闭 |
| CPU 依赖 | 无 | 无 | 无 |

保留的可选路径：`engine: crest`（`rph_core/v5/planning/conformer/crest_generate.py`）、
`engine: avgflow`（`rph_core/utils/avgflow_interface.py`、`scripts/v5/avgflow_generate.py`）；
两者与 ETKDG 共用同一四文件契约，切回是 job-spec 改动（会改 job key）。

---

## 3　实现位置

| 位置 | 改动 |
|---|---|
| `rph_core/v5/planning/conformer/etkdg_generate.py` | 新增：ETKDGv3 种子库生成（preflight、AddHs 原子序校验、按 attempt 建目录、逐 seed GFN-FF 松弛、6 kcal 预选与 `low_yield` 兜底、四文件 + manifest、GFN-FF scratch 清理） |
| `rph_core/v5/planning/conformer/crest_generate.py` | 保留（`engine: crest`）：CREST GFN-FF 全搜索、stereo gate、6 kcal 预选 |
| `rph_core/v5/planning/conformer/generate.py` | 引擎中立入口 `run_conformer_generation`，按 `engine` 分派 |
| `rph_core/utils/qc_jobs.py::run_conformer_generate` | 按 `options.engine` 分派 `etkdg` / `crest` / `avgflow`；未知引擎失败（`unsupported_engine`） |
| `rph_core/v5/planning/conformer/refine.py` | `retention_rule` 分支；`electronic_energy_only` 写 `conformers.xyz` + `best_conformer.xyz`、D8 断言、evidence；旧 `free_energy_only` 路径字段不变 |
| `rph_core/v5/planning/executor.py` | 生成证据按引擎如实标注；失败时保留诊断 |
| `rph_core/v5/planning/profiles.py` | `expected_evidence[conformer_search].retention_rule` 从 job spec 推导（切回纯配置改动） |
| `config/defaults.yaml` | L4 两个 job + `single_point` 的默认值（见 §4） |
| `tests/test_v5_etkdg_generation.py` | ETKDG 命令行、四文件契约、6 kcal 预选、`low_yield` 兜底、GFN-FF scratch 清理 |
| `tests/test_v5_crest_generation.py` | CREST 路径回归（保留） |

### 产物与 evidence

- 生成端 `generation_manifest.json`（ETKDG）：`engine=etkdg`、`engine_version`
  （RDKit 版本）、`model=etkdg_v3`、`species_id`、`role`、`mapped_smiles`、`symbols`、
  `natoms`、`etkdg`（`num_conformers`/`n_embedded`/`num_threads`/`prune_rms_thresh`/
  `random_seed`/`use_random_coords`/`use_small_ring_torsions`/`use_macrocycle_torsions`/
  `enforce_chirality`）、`gfnff`（`opt_level`/`workers`/`max_failure_fraction`/`wall_s`）、
  `n_frames`/`n_embedded`/`n_gfnff_ok`/`n_gfnff_failed`、`n_accepted`/
  `n_window_accepted`/`preselect_fallback`/`fallback_frames`、`n_stereo_accepted`/
  `n_rejected`/`n_mirrored_rescued`、`stereo_filtered`/`stereo_gate`/`stereo_gate_reason`、
  `target_accepted`/`preselect_window_kcal`/`selection_reference_kcal`、
  `energy_source`、`energies_hartree`、`relative_energies_kcal`、`raw_sha256`/
  `accepted_sha256`、`embed_wall_s`/`gfnff_wall_s`/`wall_s`、`preflight`、`complete`。
- 生成端 `stereo.jsonl`：每帧一条审计记录，`gate="disabled"`、`reason=`
  `"etkdg_enforces_chirality"`（不再假装做过 raw gate）。
- CPU 端 `evidence.conformer_ensemble`：`retention_rule=electronic_energy_only`、
  `energy_basis=gfn2_electronic`、`selection_basis=E_GFN2_electronic`、
  `energy_method=GFN2-xTB`、`n_conformers`（= 保留候选数）、`retention_policy`；
  `thermochemistry.status="skipped"`、`thermo_status="skipped"`、
  `energy_source="GFN2-xTB optimized electronic energy"`。
- CPU 端 stereo 证据区分两步：`n_accepted`/`n_rejected` 是生成端计数，
  `n_window_accepted` 才是 6 kcal 窗口后的帧数；ETKDG 路径下
  `stereo.checked=false`、`reason="stereo_gate_disabled"`、`post_opt_check=false`。
- `best_conformer.xyz` 的注释形如 `E=<hartree> rel=0.000000 conf=conf_0003`，与旧口径
  的注释格式兼容（F2 只读几何与能量表）。

---

## 4　配置摘要（`config/defaults.yaml` → `v5.levels.L4`）

```yaml
profile_id: v5_L4_etkdg_gfnff_gfn2_r2scan3c_v1

jobs:
  conformer_generate:            # CPU
    engine: etkdg
    resource_class: cpu
    method: ETKDGv3
    parameters:
      num_conformers: 2000
      num_threads: 0             # 0 = runtime cores_per_worker
      prune_rms_thresh: -1.0     # 不做 RDKit RMSD 剪枝；CPU 端统一去重
      random_seed: 12648430      # geometry.DEFAULT_SEED (0xC0FFEE)
      use_random_coords: true
      use_small_ring_torsions: false    # 实测在这类多环上拖慢且降产率
      use_macrocycle_torsions: false
      enforce_chirality: true
      max_atoms_exclusive: 500
      preselect_window_kcal: 6.0 # GFN-FF 6 kcal → accepted.xyz
      target_accepted: 256
      fallback_frames: 200       # low_yield 兜底下限
      gfnff: {opt_level: tight, workers: 0, max_failure_fraction: 0.05,
              timeout_seconds: 600}
      stereo: {require_explicit: true, rescue_global_mirror: true,
               exclude_nitrogen_centres: true}   # 只在 manifest 记录，不再执行 gate

  conformer_search:              # CPU
    engine: xtb
    method: GFN2-xTB
    retention_rule: electronic_energy_only
    energy_window_kcal: 6.0
    parameters:
      stereo_gate: false         # ETKDG 已在嵌入时约束手性
      stereo: {min_accepted: 200, low_yield_ceiling: 512, post_opt_check: false}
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
`single_point.method: HF-3c`（并清空 `grid`）。切回 CREST 生成：`conformer_generate.engine:
crest` + 其 `ewin_kcal/energy_window_kcal: 10.0` 与 `max_atoms_exclusive`。切回 AvgFlow
生成见 AvgFlow 档案 §8。

---

## 5　门禁与失败语义

| 情况 | 结果 |
|---|---|
| mapped SMILES 缺手性/E-Z、多片段、元素白名单外、原子数超限 | 生成 job `failed`（preflight） |
| `AddHs(mapped_smiles)` 原子序与符号表不一致 | `atom_order_mismatch` |
| RDKit 嵌入失败/无构象 | `etkdg_embed_failed` |
| GFN-FF 批失败率 > `max_failure_fraction` | `gfnff_batch_failed` |
| 6 kcal 内帧数 < `target_accepted` | **不失败**：`low_yield` + `preselect_fallback="lowest_n"`，补足最低 200 帧 |
| GFN-FF 成功帧数 < `fallback_frames` | 生成 job `failed`（`low_yield`） |
| GFN2 批失败率 > `max_failure_fraction` | `relaxation_failed` |
| GFN2 6 kcal 内候选 < `min_retained` | `insufficient_candidates` |
| `stereo_gate=true` 且 post-opt pass rate <0.95 | `post_opt_stereo_failure`（ETKDG 默认关闭 gate） |
| `retention_rule=free_energy_only` 且 thermo 关闭 | `thermochemistry_disabled`（旧语义保留） |
| 未知 `retention_rule` / 未知生成引擎 | `unsupported_retention_rule` / `unsupported_engine` |

没有任何路径会在 `conformer_search` 里回退到另一种生成引擎；生成引擎只由配置决定。

---

## 6　实测

### 6.1 ETKDG 路径（138–139 原子，气相，10 核）

批次 `testset_etkdg_full_20261211`（`row_065` / `row_067`，L4 六个 job 全部 `done`）。
每物种 2000 seeds，`num_threads=10`：

| 物种 | embed | GFN-FF | 生成合计 | 6 kcal accepted | 备注 |
|---|---:|---:|---:|---:|---|
| row_065 反应物 | 467.9 s | 356.3 s | 826.1 s | 200 | `low_yield` 兜底（窗口仅 5 帧） |
| row_065 产物 | 709.4 s | 287.8 s | 999.3 s | 770 | — |
| row_067 反应物 | 441.5 s | 340.3 s | 783.8 s | 265 | — |
| row_067 产物 | 513.9 s | 320.4 s | 836.2 s | 443 | — |

下游 GFN2 精修（同一批次实测）：row_065 反应物 1486.8 s / 产物 5686.5 s；row_067 反应物
2250.6 s / 产物 3842.5 s；排序单点 r²SCAN-3c 248–299 s。L4+L3 两行总墙钟 3h29m–3h54m
（74.0 core-h，见 `testset_etkdg_20261210/STABILITY_REPORT.md`）。

### 6.2 立体化学审计

pilot（`testset_20261209/CONFORMER_ACCELERATION_STUDY.md` §2.5）：row_065/067 反应物各
100 帧、产物各 50 帧，pipeline gate 与独立 `AssignStereochemistryFrom3D` + 异构 SMILES
双检 **350/350 accepted，0 次全局镜像救援，0 次手性翻转**。GFN-FF `tight` 松弛未翻转任何
中心。生产批次中 `n_stereo_accepted = n_frames = 2000`、`n_mirrored_rescued = 0`。
**局限**：只覆盖两个 scaffold；氮中心按 gate 默认被排除；gate 本身在默认口径下关闭。

### 6.3 ETKDG vs CREST 的对齐证据（2026-12-11 复核）

对比对象是 CREST 那次未完成运行的中间系综（`crest_conformers.xyz`，row_065 50 782 帧 /
row_067 44 254 帧；CREST 3.0.2 的 GFN-FF 与 xTB 6.7.1 存在约 1 kcal 量级的版本差）：

| 指标 | row_065 反应物 | row_067 反应物 |
|---|---:|---:|
| ETKDG 最低 GFN-FF | −21.573140 Ha（塌陷帧） | −21.326191 Ha |
| ETKDG 次低（剔除塌陷） | −21.565031 Ha | −21.326059 Ha |
| CREST 最低 GFN-FF | −21.565349 Ha | −21.324538 Ha |
| 最低能差（ETKDG − CREST） | **+0.20 kcal**（剔除塌陷后） | **−1.04 kcal** |
| 6 kcal 窗内帧数（各自锚定自身 min；ETKDG / CREST） | 5（兜底 200）/ 23 208 | 265 / 1 202 |
| 回转半径中位数（ETKDG / CREST） | — | 4.97 / 4.96 Å |

**结论**：能量层面 ETKDG 2000 seeds 已覆盖 CREST 的最低能区（1 kcal 量级内，且 row_067
略占优）；但两者低能构象**几何不重合**（最近邻重原子 RMSD 中位数 1.74 Å），说明这是
柔性分子在同一能量区内的简并构象，而不是逐帧复现。CREST 系综未完成最终优化，上表
的"CREST 最低"是下界估计。**尚未验证**：低能盆地的 RMSD 召回率、产物侧最低能对比、
以及下游 ΔE‡ 的 A/B（`CONFORMER_ACCELERATION_STUDY.md` §170 给出的验收是 2–3 个反应
`|ΔΔE‡| ≲ 1 kcal/mol`，目前没有执行记录）。

### 6.4 CREST 路径基准（`engine: crest`，68 原子底物）

保留 CREST 引擎的历史实测作为对照：基线 CREST **GFN2** 搜索 13.22 h；新口径
CREST GFN-FF 生成 1832.3 s + GFN2 tight 精修 585 帧 2644.2 s + r²SCAN-3c 103.3 s
= **1.28 h（10.4×）**，最低 GFN2 电子能差 **+0.0037 kcal/mol**、最优几何重原子 RMSD
**0.0195 Å**（同一盆地）。完整数据见 `.v5_local/l4_electronic_bench/REPORT.md`。

---

## 6.5　与 V5.1 计划的关系

`docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md`（2026-12-08 冻结）§2.6 把「生产默认引擎改为
CREST/GFN-FF」列为待签核项。**该条已被 2026-12-11 的实测修订**：CREST iMTD-GC 在
138–139 原子底物上 23.4 h 未完成，不具备生产可用性；默认因此落在 ETKDGv3 + GFN-FF，
CREST 降为可选引擎。V5.1 的其余决策（GFN2 tight 全窗精修、电子能排序、r²SCAN-3c 单点、
取消 HF-3c/mRRHO）不变。

- 已落地：ETKDGv3 采样、6 kcal GFN-FF 预选、全窗 GFN2 `tight` 精修、按 GFN2 电子能
  排序、最低构象 r²SCAN-3c、取消 HF-3c/mRRHO。
- 尚未实现（V5.1 P1，不阻塞当前默认）：精修前的结构多样性 / 反应中心几何筛选与
  **自适应精修预算**（64/128/256/512…）。当前实现是「固定全窗精修」。
- 待补验收（P0）：ETKDG 与 CREST 的低能盆地召回率 ≥90% 门槛、下游 ΔE‡ 的 A/B。

---

## 7　风险与取舍

1. **丢熵项**：`electronic_energy_only` 不计算 mRRHO 熵项；298 K 下熵项可达数 kcal，
   而 GFN2 前 5 个构象电子能差可能 <0.1 kcal —— 电子能最优 ≠ 自由能最优。这是用户
   明确选择的口径；需要熵项时切回 `free_energy_only`（代码路径仍在）。
2. **6 kcal 预选截断**：ETKDG 2000 seeds 中约 10–19% 进入 GFN2；理论上存在
   「GFN-FF >6 kcal、GFN2 <6 kcal」的构象被漏掉。三例 CREST 实测的 GFN2 全局极小都在
   GFN-FF 6 kcal 内（第 5/1/3 名），但换数据集前应抽查。
3. **立体化学口径放宽**：默认口径不再执行 raw/post-opt stereo gate，完全信任 ETKDG 的
   `enforceChirality`。两个 scaffold 的 350 帧审计通过，但**氮中心、多个 E/Z、新环系**
   没有覆盖；新底物类别应先用 gate 审计再依赖。
4. **GFN-FF 塌陷**：单个塌陷帧会锚偏 6 kcal 窗口（row_065 实测：窗口只剩 5 帧，该帧
   GFN2 后高约 162 kcal）。靠 `low_yield` 兜底 + CPU 端 GFN2 窗口裁决，但兜底会引入
   最高能帧；若兜底触发频率上升，说明力场对该 scaffold 不可靠。
5. **小环/大环 torsion 项关闭**：为速度与产率关闭，环 puckering 交给 GFN-FF 松弛。
   这是有意的质量取舍，换环系前应重新验证。
6. **r²SCAN-3c 放在 GFN2 几何上**：几何层级不匹配（键长差 0.02–0.05 Å），张力体系可能
   有 1–3 kcal 系统偏差；同一流程内部自洽，但不要与「B97-3c OPT 后 r²SCAN-3c」的老数据
   直接混用。
7. **CREST 参考不完整**：12-09 的 CREST 运行未完成，任何"ETKDG vs CREST"的最低能比较
   都只能当量级参考，不能当严验收。

---

## 8　验证命令

```bash
python -m py_compile rph_core/v5/planning/conformer/refine.py \
  rph_core/v5/planning/conformer/etkdg_generate.py \
  rph_core/v5/planning/conformer/crest_generate.py rph_core/utils/qc_jobs.py
python scripts/ci/check_imports.py rph_core
pytest -q tests/test_v5_etkdg_generation.py tests/test_v5_crest_generation.py \
  tests/test_v5_l4_two_jobs.py tests/test_v5_l4_real_mocked.py \
  tests/test_v5_planning.py tests/test_v5_stereo_postopt.py \
  tests/test_v5_conformer_ensemble.py
```

复现 ETKDG 生成批次：见 `docs/V5_L4_ETKDG_WORKFLOW.md` §6 与
`.v5_local/calculations/test/testset_etkdg_full_20261211/`。
复现 CREST 基准：`engine: crest` 仍是可跑路径（`tests/test_v5_crest_generation.py`），
历史实测数据在 `.v5_local/l4_electronic_bench/`；12-09 那次未完成运行的中间系综保留在
`.v5_local/calculations/test/testset_20261209/`。

---

## 9　参考

- `docs/V5_L4_ETKDG_WORKFLOW.md`：ETKDG 工作流、成本模型与验收记录
- `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` / `docs/V5_L4_AVGFLOW_ASSET_ARCHIVE.md`：
  AvgFlow 前身设计与资产归档（历史）
- `docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md`：V5.1 计算协议（§2.6 已被本档修订）
- `.v5_local/crest_gfnff_bench/{HANDOFF.md,REPORT.md,summary.json,quality.json}`：
  GFN-FF 基准、GFN2↔GFN-FF 墙钟与「GFN2 全局极小在 GFN-FF 集合中的位置」
- `.v5_local/testset_20261209/CONFORMER_ACCELERATION_STUDY.md`：ETKDG pilot 与
  CREST 参考系综的首次对比
