# V5-L4 AvgFlow 构象工作流设计（CREST 替换）

- 状态：设计稿 v0.3，2026-12-06。**尚未实现**。定稿方案见 **§0.5（纯替换 + 4096 raw seeds）**；§0–§10 其余内容是通用分析与备选。
- 范围：V5 stage 1 的 L4 `conformer_search`；把 CREST/GFN2 的“搜索”换成 NVIDIA AvgFlow 64M。
- 不改：V4 S0–S4；`qc_asset.v1` 契约；`rph_features` 对构象系综的消费方式。
- 开发计划：[`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md)
- 依据：`AVGFLOW_BENCHMARK_REPORT.md`（13 物种、8192 构象、1070 Ti）+ 本机 GFN2 补充实测（见 §2.3）+ 集成面审计 `.ds_scratch/l4_surface/SURFACE_MEMO.md` + AvgFlow 适配器/立体化学实测 `.ds_scratch/avgflow_wf_probe/ADAPTER_MEMO.md` + 盆地回收实验 `.ds_scratch/avgflow_wf_probe/coverage/COVERAGE_MEMO.md`。

---

## 0.4　2026-12-07 变更：拆成两个 job（GPU 生成 / CPU 计算）

集群的 GPU 节点与 CPU 节点通常分开计费；一个任务里同时申请 GPU 和 CPU 会浪费卡时。因此 L4 拆成两个可独立调度、独立重算的 job：

| Job | job_type | resource_class | 内容 | 输出 |
|---|---|---|---|---|
| A | `conformer_generate` | `gpu` | 只跑 AvgFlow 4096 raw | `raw.xyz` + `generation_manifest.json` |
| B | `conformer_search` | `cpu` | stereo → GFN2 → dedup → 6 kcal → thermo → G-only 系综 | `candidates.xyz`、`conformers.xyz`、`thermo.json`、`best_conformer.xyz` |

- B 依赖 A；F2 仍只读 B 的 `conformer_search` 资产，契约不变。
- 提交方式：GPU 节点 `rph-c run --class gpu --level L4`；CPU 节点 `rph-c run --class cpu --level L4`；共享 `--out` 与 ledger。
- 重算：`--recompute generate|search|thermo|all`；`--recompute generate` 递增 `recompute_epoch`，CPU job_key 失效；执行时再校验 raw hash。
- 本节优先于 §3.1/§3.3/§6 里“单 obligation”的旧描述；详细任务见 [`V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md`](V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md)。

---

## 0.5　定稿：纯替换 + 4096 原始种子（本次采用）

> 前提：**L4 不再调用 CREST**，每个 species 固定生成 **4096 个原始 AvgFlow 帧（seed）**；立体化学过滤后实际可用帧数由产率决定。若“4096”你指的是“过滤后可用 4096 帧”，生成量需要除以产率（039_1 约 5.3×），与“固定 4096 种子”冲突——下面的定稿按 **4096 raw** 设计。

### 0.5.1 固定流水线（开发机合并视图；生产按 §0.4 拆两个 job）

```text
[0] preflight（硬门禁）
     GPU / checkpoint sha256 / 单片段 / natoms<100 / 元素白名单 / 立体化学显式
     → 任一失败：该 species 直接 failed，不生成、不回退
[1] generate：固定 4096 raw，2×2048 轮（可 4×1024）
     Euler 100 步，uniform，batch 64→32→16
     seed_r = fold_in(key(job_seed), r)；np.random.seed(job_seed ^ 0x5EED)
[1b] stereo filter：逐帧判目标手性（排除 N）+ E/Z；整体镜像救援；不可救援丢弃
     记录 yield = accepted / 4096
[2] GFN2 opt：只对 accepted 帧，normal，20 并发，1 线程/构象
     失败先 --cycles 500 重试 1 次
[3] dedup：重原子、对称性感知 RMSD < 0.5 Å，能量升序贪心
[4] select：E ≤ E_min + 6 kcal；升序；截断 1000（F2 cap）
[4b] thermo（默认 top100，可选 all）：
     HF-3c SP（ORCA）→ xTB GFN2 --bhess --enso → G = E_HF3c + G_RRHO
     → 相对 ΔG、Boltzmann 布居、G_conf；写 thermo.json
[5] final ensemble：**只保留 thermo pool（top100 或 all）**，按 G 升序
     → conformers.xyz（注释 = G_total；6 kcal 里其余帧直接丢弃）
     best = G-min；热化学不完整时回退电子 top100 → best_conformer.xyz
     L4 single_point（HF-3c）照旧跑 best
[6] evidence + cleanup（释放 GPU lease）
```

没有“补样到 8192”，没有“产率低就回退 CREST”，也没有 `saturated` 自适应停止。生成量是固定的，质量差异只用 `yield` / `n_accepted` / `quality_tier` 记录下来。

**口径开关**：`budget_mode: raw`（默认，固定 4096 原始帧）或 `accepted`（按实测产率放大到 4096 个可用帧）。选 `accepted` 时 039_1 需要 ~21k 原始帧（约 1.8 h GPU），与“固定 4096”冲突，需同步把 `max_raw_conformers` 提到 21504；下面的成本和验收按 `raw` 口径。

### 0.5.2 失败与质量分级（纯替换的关键）

| 情况 | 处置 |
|---|---|
| GPU/CUDA 缺失、OOM 降级后仍失败、checkpoint 缺失/哈希不符 | species `failed`，`error` 写具体原因；不生成任何“看起来 done”的资产 |
| natoms ≥ 100、多片段、元素不在 35 元素白名单、立体化学未指定 | preflight `failed`，不进入 GPU |
| `accepted < min_accepted`（默认 128） | `failed`，reason=`low_stereo_yield`；不拿 100 来个构象硬做 F2 |
| `128 ≤ accepted < 512` | `done`，`quality_tier="low_yield"`，evidence 写 yield/原因；F2 照常计算，ML 侧可据此降权/剔除 |
| `accepted ≥ 512` | `done`，`quality_tier="normal"` |
| 成功 G 帧 < 20 | `failed`，不产出坏系综（只保留有自由能的帧） |

批次层面加一道 **preflight gate**：L4 批跑前先对所有 species 做 GPU/原子数/片段/元素/立体化学检查；有 species 不合格就在批次报告里列出，不阻止其他 species 跑，但要在批结束时给出“L4 覆盖率”和失败清单。纯替换意味着这些洞不会被 CREST 补上，必须显式可见。

### 0.5.3 4096 raw 能拿到什么（按实测外推）

| species | 4096 raw 的 accepted（按产率） | 全局最低能 | ≤1 kcal 盆地 |
|---|---:|---|---:|
| 034_1 | ~4096（产率≈1.0） | K=32 命中，比 CREST 高 0.013 kcal | 12–13/13（最后一个盆地 raw 首现 #4120，4096 属于临界） |
| 003_1 | ~2620（手性镜像救援后 1.0 × E/Z 0.64） | 预计命中 | 待 pilot |
| 052_1 | ~3236（产率≈0.79） | 预计命中 | 待 pilot |
| 039_1 | ~780（手性 14.3% × E/Z 67% ≈19%） | K=192 命中，比 CREST 低 1.88 kcal | 5–6/6（缺失盆地 raw 首现 #467，4096 足够） |
| product（多环并中心） | 未知，取决于环约束 | 待 pilot | 待 pilot |

关键点：**4096 raw 对“全局最低能”绰绰有余**（034_1 K=32、039_1 K=192 就命中）；对“收全所有 ≤1 kcal 盆地”，034_1 的最后一个在 #4120，4096 是临界值。定稿**不做单物种特调**：如果 pilot 发现 034_1 只有 12/13，就按 12/13 记录，不把预算提到 4608。

### 0.5.4 成本（4096 raw / species）

| 项 | 68 原子 | 47 原子 |
|---|---:|---:|
| AvgFlow 生成（4096） | 21 min | 11 min |
| 立体化学过滤 | 10–30 s | 10–30 s |
| GFN2 opt（accepted 4096，空载/负载） | 31 / 47–62 min | 14 / 21–28 min |
| GFN2 opt（accepted 780，039_1 量级） | — | 4–9 min |
| 去重/选择（6 kcal） | 1–3 min | 1–3 min |
| 热化学 top100（HF-3c + mRRHO） | 20 min | 9 min |
| HF-3c SP（best，可复用） | 12–17 s | 12–17 s |
| **合计（68 原子，产率 1.0，top100）** | **~1.2 h 空载 / 1.5–1.8 h 预算** | — |
| **合计（47 原子，产率 0.19，top100）** | — | **~0.4–0.6 h** |
| **`all` 热化学额外** | **+1.5–2 h** | **+0.5–1 h** |

24 个 species（11 条边 × ~2）按平均 0.8–1.2 h 估：**20–29 h（20 物理核，top100）**；GPU 占用约 6–9 h，其余是 xTB。`all` 全批再加 ~36–48 h。比 CREST 的 58–98 h 低，且没有“某个柔性强分子跑 12.6 h”的尾部风险。

### 0.5.5 配置覆盖（相对 §5 草案）

```yaml
v5:
  avgflow:
    fallback_engine: null                  # 纯替换：绝不回退 CREST
  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      jobs:
        conformer_search:
          engine: avgflow
          parameters:
            generation:
              n_seeds_raw: 4096
              round_raw_size: 2048
              max_raw_conformers: 4096
              early_abort_frames: 256      # 可选：前 256 帧产率 <3% 时提前失败
            stereo:
              calibration: prefix_of_seeds # 标定帧算在 4096 内，不额外生成
              require_explicit: true
              rescue_global_mirror: true
              exclude_nitrogen_centres: true
              min_accepted: 128
              low_yield_ceiling: 512       # 128–511 标 low_yield
            relaxation:
              opt_level: normal
              retry_cycles: 500
              per_conformer_timeout_seconds: 600
            retention:
              rmsd_threshold_A: 0.5
              max_retained: 1000
              min_retained: 20
```

**定稿与前面章节的差异**：§3.5 的“自适应补样到 8192”、§6.3/§8.1 的“回退 CREST”、§7 的“accepted 8192”都是被否决的备选；以本节为准。

---

## 0　结论（通用分析；定稿以 §0.5 为准）

> 本次已拍板 **纯替换 + 4096 原始种子**，因此下面第 5–8 条里的“自适应/回退 CREST”不再采用；具体以 §0.5 为准。

1. **不能只改 `engine: crest → avgflow`。** AvgFlow 只产出几何、不产出能量；而 L4 的保留、排序、F2 特征和 L4 参考能都建立在 GFN2 电子能上。必须补一条
   **生成 → 立体化学过滤 → GFN2 精修 → 去重/保留 → 排序** 的流水线。
2. **不能拿 GFN2 单点代替精修。** 本机 200 构象实测：原始几何的 GFN2 SP 与 GFN2 opt 的 Spearman 只有 **0.57**；用 `SP ≤ min+3 kcal` 预筛，真低能构象（opt ≤ 3 kcal）只召回 **42%**。AvgFlow 的局部键长可信，但局部张力/环 puckering 未松弛，单点排序会系统性错杀。
3. **比覆盖率更要命的是立体化学：AvgFlow 64M 对绝对构型和 E/Z 是盲的。** 源码里 `chiral_tag` 算了但没拼进原子特征（`data_utils.py:55,60` vs `:84-85`），键特征只编码键级（`:94-107`）。实测 034_1/003_1 约一半构象是整体镜像，052_1 有 21% 局部反转，**039_1（3 个手性中心）只有 14.3% 的帧能靠整体镜像救回**；E/Z 也约 50/50。**必须逐帧过滤 + 整体镜像救援**；纯替换下不按产率放大生成量，而是用 256 帧前缀标定做提前失败/质量分级。AvgFlow 对高立体复杂度物种的产率会很低（039_1 约 19%），这些物种的 L4 数据会变少或失败——这是纯替换必须接受的代价。
4. **推荐形态：一个 `conformer_search` obligation 内部做六阶段**（generate → stereo filter → GFN2 relax → dedup → select 6 kcal → thermo），`engine: avgflow`；`qc_asset.v1`、F2 文件名/能量注释格式全部保持兼容。这样 planning、job_key、resume、F2 都不用重写。
5. **定稿生成量：每个 species 固定 4096 个原始种子（raw）**，不做自适应补样。过滤后 `accepted = 4096 × 产率`；产率只影响质量分级，不改变 4096 预算。基准报告里的 8192 是原始帧，不是有效帧。
6. **成本量级**（68 原子、1070 Ti + 20 物理核，4096 raw）：生成 21 min；GFN2 opt 按 accepted 0–4096 计，空载 0–31 min；热化学 top100 约 20 min（all 约 1.5–2 h）。产率 1.0 的物种约 **1.2 h 空载 / 1.5–1.8 h 预算**（top100）；24 个 species 约 **22–30 h**。仍优于 CREST 的 58–98 h，且没有“单个柔性强分子跑 12.6 h”的尾部风险。
7. **纯替换：没有 CREST 回退**。GPU/OOM/原子数/元素/立体化学硬门禁失败 → species `failed`；`accepted < 128` → `failed`；`128–511` → `done` + `quality_tier="low_yield"`；`≥512` → normal。批次前做一次 preflight gate，失败清单必须显式可见。
8. **验收门槛**：13 物种离线回放（每物种取前 4096 raw）+ `row_039`/`row_051` 端到端；要求全局最低盆地命中、034_1 的 CREST ≤1 kcal 盆地 12–13/13、039_1 5–6/6、F2 `preorganization_energy_kcal` 漂移 ≤0.3 kcal；低产率物种按 §0.5.2 标记，不要求“全部 13/13”。

---

## 1　现状：L4 到底在做什么

### 1.1 计划层

`rph_core/v5/planning/profiles.py:89-105` 的 `_LEVEL_JOB_PLAN["L4"]`：

| 项 | 现状 |
|---|---|
| `minimum_roles` | `("active_species", "product")`（`L4_CONFORMER_ROLES`，`:49`；可由 `v5.levels.L4.conformer_roles` 覆盖，未提交改动） |
| `minimum_jobs` | `("conformer_search",)` |
| `minimum_single_points` | `("single_point",)` |
| `minimum_single_point_scope` | `"ranked_retained_conformers"` |
| `minimum_single_point_dep` | `"conformer_search"` |

`obligations.py:609-630` 按 role 展开：每个 role 一条 `conformer_search`，再一条 `single_point`（`conformer_scope=ranked_retained_conformers`）。

### 1.2 执行层

`executor.py:1338-1404` 的 `_run_conformer_search`：

- 调 `CRESTInterface.run_conformer_search`（`qc_interface.py:1512`），GFN2、气相、`--ewin 10`；
- 取 `crest_conformers.xyz` 第一帧写 `best_conformer.xyz`，作为该 species 的“最佳几何”；
- `evidence["conformer_ensemble"] = {geometry_file, energy_file, energy_method: "GFN2-xTB", n_conformers}`；
- 资产 `files` 仍是 `input_xyz / opt_xyz / log` 三件套。

**注意**：`single_point` 的 `_run_single_point`（`executor.py:1101`）只取 species 的“最佳几何”，`conformer_scope` 只是资产元数据，**并没有真的对 retained conformers 逐个跑 HF-3c**。dry-run 的 `assets.py:516-519` 会伪造 `per_conformer/ranked`，`test_v5_planning.py:1778` 因此是假阳性；真跑没有 per-conformer SP。首期保持“best 一条”，见 §9 决策点 3。

另有两个现存问题要在 AvgFlow 分支一并修：

- `executor.py:1339` 直接 `from qc_interface import CRESTInterface`，绕过了 `qc_jobs` 的统一入口；
- `build_real_asset` 的 `engine_version`（`executor.py:1842`）写的是 `orca_version or "6.1.1"`，对 conformer 资产会谎报 ORCA 版本。

### 1.3 下游 F2 真正读什么

`rph_features/conformal.py`：

| 事实 | 位置 | 含义 |
|---|---|---|
| `ENSEMBLE_CONFORMER_CAP = 1000` | `:55` | F2 最多读 **前 1000 帧**，文件按升序排时即“最低 1000 个” |
| 能量取 XYZ 第二行注释里的**第一个浮点数**，单位 hartree | `:368-380` | 注释必须以 `-89.43151193` 这类绝对值开头 |
| `conformer_ensemble` evidence 优先 | `:661-698` | 可用自定义文件名（`conformers.xyz`），不必叫 `crest_conformers.xyz` |
| `crest.energies` 只做“首帧是否最低”的交叉校验 | `:509-550` | 第二列 kcal/mol；没有也能跑，但会少一条校验 |
| F2 特征基于这 ≤1000 帧 | `:1000-1105` | `span / mean / n_hit / hit_ratio / preorganization_energy` |

实测 `row_034_1` 的 CREST 系综 5057 帧、能量跨度 9.97 kcal；F2 实际只看到最低 1000 帧，跨度 3.85 kcal、均值 2.87 kcal。**所以“最终只保留 ≤1000 帧”不是偷工减料，而是与 F2 现有有效视图对齐。**

定稿后，L4 的 `conformers.xyz` 只含**有自由能的帧**（默认 top100），F2 的 `n_valid_conformers` 会从“最多 1000”降到约 100；这是自由能口径的直接代价，pilot 需要重新对比 F2 特征分布。

### 1.4 口径与成本

- 气相（`solvent: ""`）、`retention_rule: electronic_energy_only`、`energy_window_kcal: 10.0`、`deduplicate: true`（`config/defaults.yaml:915-940`）。
- 现状 L4 SP 是 **HF-3c**（`config/defaults.yaml:932-937`）；部分文档写 r²SCAN-3c，是旧口径，设计收口时一并修正。
- 实测成本：`row_039` L4 约 1.16 h/边；`row_034` active species 的 CREST 单跑 **45524 s（12.6 h）**；13 物种 CREST 合计 55.1 h（报告 §6）。

---

## 2　AvgFlow 的边界（能替换什么、不能替换什么）

### 2.1 能力

- 模型：64M DiT，SO(3)-averaged flow matching + reflow（ICML 2025），JAX/Flax nnx。
- 生成：Euler 100 步、uniform schedule、batch 64；输出**只有坐标**，无能量、无频率。
- 训练分布：GEOM-Drugs；本批含 Si/TBS 保护基，属分布外。
- 硬件：1070 Ti 8 GB（Pascal）实测可跑；3.4–4.0 构象/s（68 原子、100 步）。
- 输出原子序 = `Chem.AddHs(Chem.MolFromSmiles(input_smiles))` 的原子序；与 CREST 的 XYZ 序不同（基准里用 `rdDetermineBonds + GetSubstructMatch` 做的映射）。
- **适用范围：natoms < 100**。AvgFlow 的 `data_utils.py:163,178` 在 `num_nodes >= 100` 时切到 ARPACK（随机起始向量、可能不可复现），所以本工作流严格拒绝 ≥100 原子的体系；99 原子的成本按 68 原子的 1.5–2× 估，pilot 实测。

### 2.2 基准报告的关键数字

| 构象数 | 平均 COV-R（≤1 kcal 盆地、RMSD<0.5 Å） | 完整覆盖分子数 |
|---:|---:|---:|
| 32 | 12.7% | 0/13 |
| 512 | 57.5% | 3/13 |
| 2048 | 87.8% | 8/13 |
| 4096 | 94.2% | 10/13 |
| 8192 | 97.9% | 11/13 |

- 最低能构象首次命中：中位数第 343 个、均值 1108、最晚 7872。
- 8192 仍有两个柔性强物种不完整（`051_1` 95%、`052_1` 78%）。
- 局部几何可信：C–Si 1.901 vs 1.909 Å、C–H 1.086 vs 1.087 Å、O–Si 1.617 vs 1.638 Å。

### 2.3 本机补充实测（决定“必须精修”）

在 `row_034_1`（68 原子）上随机抽 200 个 AvgFlow 构象，逐个跑 GFN2 SP 与 GFN2 opt（`/opt/xtb-6.7.1/bin/xtb`，单线程）：

| 指标 | 结果 |
|---|---|
| SP 耗时 | 均值 0.97 s、中位 0.35 s（并发 40 时受调度影响，取 0.35 s 作成本） |
| opt 耗时（normal，单线程、空载） | 中位 **9.15 s**（034_1，68 原子）；30 并发时中位 21.4 s、p90 39.5 s |
| SP vs opt 能级秩相关 | Spearman **0.566** |
| 若按 `SP ≤ min+3 kcal` 预筛 | 真低能（opt ≤3 kcal）98 个里只召回 **41 个（42%）** |
| `SP ≤ min+10` 预筛 | 保留 96% 构象，基本不省工作量 |
| FF（MMFF）预优化后再 GFN2 opt | 中位耗时几乎不变；**40% 构象落到不同盆地**，`\|ΔE\|` 均值 1.32 kcal → 不可用作预筛 |
| `--opt loose` | 快 2.2×，但能量相对 normal 平均偏 **0.88 kcal**、最大 3.5 kcal → 不可用于最终能量 |
| 原始构象两两重原子 RMSD | 最近邻最小 0.62 Å、中位 1.86 Å → **没有可先聚类再精修的近重复**，聚类省不了 opt |

**结论：AvgFlow 替换的是“搜索”，不是“能量”。GFN2 精修必须对（几乎）全部生成构象做；SP 预筛、FF 预优化、loose opt 都不能安全地省这一步。**

#### 2.3.1 GFNFF 能替代 GFN2 opt 吗？（实测：不能）

同一批 100 个 `034_1` 构象，比较三种省时方案：

| 方案 | 中位耗时/构象 | 与 GFN2 opt 的秩相关 | 相对能偏差 | 盆地一致性 | 结论 |
|---|---:|---:|---:|---|---|
| GFNFF opt + GFN2 SP | 0.64 + 0.63 = **1.27 s** | Spearman **0.58** | 相对能偏差均值 **1.32 kcal**；仅 26% ≤0.5 kcal | — | 不能用于排序 |
| GFNFF 预优化 + GFN2 opt | 0.64 + 13.15 = **13.8 s**（负载下） | 0.77 | 绝对能差均值 0.59 kcal；26% >0.5 kcal | **26% 落到不同盆地** | 不能替代 |
| 直接 GFN2 opt | **9.15 s 空载 / 18–21 s 负载** | 1.0 | 0 | 基准 | 采用 |
| 只做 GFN2 SP（不 opt） | 0.35 s | 0.57 | 42% 真低能召回 | — | 已否决 |

- GFNFF 的势能面与 GFN2 不同：它会把几何拉到一个“GFNFF 极小”，再用 GFN2 单点读能，秩相关只有 0.58；相对能偏差 1.3 kcal，足以改变 1 kcal 内的排序。
- GFNFF 预优化后再做 GFN2 opt 虽然快 ~25%，但有 26% 的构象落到不同盆地——对“保留每个低能盆地”的 L4 是不可接受的。
- 结论：**L4 的最后一次几何优化/能量排序必须是 GFN2（或更高）**；GFNFF 只能当“粗清理”，不能当 L4 的 opt。省成本的杠杆是 4096 的 N，不是换 GFNFF。GFN1 可能比 GFNFF 更接近，但未验证，不要默认。

补充说明：上表是 68 原子、含 Si 的柔性分子；47 原子的 `row_039_1` 空载中位 **3.98 s/构象**、30 并发 6.0 s。精修成本随原子数近似线性。**并发越高单构象越慢**（本机 20 物理核 + 40 线程，20 路是拐点）；预算按空载 1.5–2× 估。

### 2.4 立体化学盲区（比覆盖率更关键）

**源码事实**：`data_utils.py:55,60` 把每个原子的 `chiral_tag` 算了出来，但 `:84-85` 的 `atom_features` 没有拼进去，`x = concat(x1, x2)` 里没有手性；`get_bond_features`（`:94-107`）只 one-hot 键级，不含 E/Z。**模型从入口就看不到绝对构型。**

**实测**（每物种抽 256 帧，用与 CIP 无关的手性体积判据；CREST 参考 5057 帧 100% 同号）：

| 物种 | 手性中心 | 全对 | 整体镜像（可救援） | 局部反转（不可救援） | 有效产率（镜像救援后） |
|---|---:|---:|---:|---:|---:|
| `034_1` | 1 | 126 | 130 | 0 | 100% |
| `003_1` | 1 | 123 | 133 | 0 | 100% |
| `052_1` | 2 | 99 | 104 | 53 | 79% |
| `032_1` | 0（未定义） | — | — | — | 不适用 |

E/Z 同样约 50/50：`003_1` 163/256、`006_1` 128/256、`032_1` 129/256 与目标一致。

**产率随手性中心数快速下降**：`039_1` 有 3 个手性中心 + 1 个 E/Z，400 帧里全对 52、全反转 62、局部反转 286，**整体镜像救援后产率仅 14.3%**；再叠加 E/Z（67% 正确），实际可用约 19%。这不是“多生成一点”能解决的——4096 有效帧需要 ~21k 原始帧（约 2 h GPU）。因此必须**按物种做小样本立体化学标定**（256 帧，算在 4096 内，约 30–60 s GPU），用于提前失败/质量分级；纯替换下不靠“多生成”来救。

注意：产物物种常有 3–5 个环并/稠合中心，这些中心可能被环拓扑约束，产率未必像无环中心那样独立随机；不能用手性中心数简单外推，**必须用标定帧实测**。

**对基准报告的正确读法**：

- COV-R 是“靠对的那一半”达成的；报告 §6 的 11.2× 加速比，按有效产率打折后约 **5.6–11×**（取决于物种有几路构型特征）。
- 报告里的 8192 是**原始帧**；对产率 ≥0.35 的物种，过滤后剩 4096–8192 可用；对 039_1 这类低产率物种只剩 ~19%。**定稿的 4096 一律指原始帧**；过滤后叫 `accepted`。
- 基准的“最低能构象首现中位数 343”同样应按有效帧理解（≈原始 700）。

**判断不依赖 CREST**：目标立体集合来自 species 的 isomeric `mapped_smiles`/graph，不是来自 CREST。CREST 只在验证阶段当独立参照（确认参考系综的手性符号一致、量化产率），生产过滤器不读 CREST。

**过滤器设计**（在生成之后、GFN2 精修之前跑，省一半 CPU；实测安全）：

1. 从 species 的 isomeric `mapped_smiles` 取目标立体集合：四面体中心（**排除 N**，因为 `geometry.py:70-90` 的 `_relaxed_nitrogen_copy` 本来就不认 N 手性）+ E/Z 键；按 **map number** 对齐，与原子序解耦。
2. 每帧：`AssignStereochemistryFrom3D` → `FindPotentialStereo(cleanIt=True)` 去掉 Si(Ph)₂、tBu 这类假中心 → 只比较目标集合。
3. 不匹配时先试**整体镜像**（x→−x）再判；通过则保留镜像帧（成本 0），否则丢弃。
4. 记录每帧 `{ok, mirrored, n_centres, n_inverted, ez_ok, reason}` 到 `stereo.jsonl`；每轮汇总产率。
5. 产率记录到 evidence/`quality_tier`，**不改变 4096 的固定预算**（定稿不做自适应补样）。
6. `accepted < min_accepted`（128）→ 失败；`128–511` → `low_yield`；不回退 CREST（纯替换）。

**精修前判断是否可靠**（实测）：同一批帧在 raw 几何与 GFN2 opt 几何上分别判手性，034_1 200/200、039_1 400/400 帧分类完全一致；E/Z 只有 1/400 帧翻转。说明 AvgFlow 的局部几何足以在精修前读出构型，**先过滤再精修是安全的**；精修后再做一次抽查（记录 raw/opt 分类不一致数）即可，不必把过滤推迟到 opt 之后。

**预检**：species 的 SMILES 若存在未指定的手性中心或 E/Z（RDKit `FindPotentialStereo` 有 `specified=NoSpecified`），先 `EnumerateStereoisomers` 枚举，或直接失败——不能假设 AvgFlow 会替我们采样构型异构体，也不能把 E/Z 不同的分子混进同一个系综。

**不要用 `post_hoc_flip_mol`**：`AssignAtomChiralTagsFromStructure` 会给假手性原子打 tag（实测 034_1 被标出 13 个“中心”，含 `[Si@@]` 和 tBu 的 `[C@@]`），canonical SMILES 永远不等于 `gt_smis`，于是**本批 13/13 物种的每个构象都被镜像**；它也只能修整体反转，修不了 052_1 的局部反转，更看不见 E/Z。替换为上面的逐帧过滤器。

### 2.5 AvgFlow 不解决的问题

- 不提供 GFN2/DFT 能量，也不提供热化学；
- 不保证绝对构型/E/Z（见 §2.4，必须外部过滤）；
- 对 Si/TBS 分布外，覆盖率可能偏低；
- 权重 3.1 GB，NVIDIA Open Model License，不能进公开仓库；
- 当前 1070 Ti 上只能 GPU 跑；CPU 约 26 s/构象，8192 要 59 h/物种，不能作生产后端。

---

## 3　推荐工作流

### 3.1 总览（定稿：纯替换 + 4096 raw）

```text
obligation: conformer_search (level=L4, role=active_species|product, engine=avgflow)
│
├─ [0] preflight（硬门禁）
│    ├─ GPU lease + jax.default_backend()=="gpu"
│    ├─ 单片段、natoms<100、元素白名单、charge/multiplicity
│    ├─ 立体化学目标（mapped_smiles，排除 N）+ E/Z；未指定 → 失败/枚举
│    ├─ checkpoint / venv / sha256
│    └─ 固定预算：4096 raw，2×2048 轮
│
├─ [0b] 可选：前 256 帧产率探针（算在 4096 内，不额外生成）
│    └─ 256 帧过滤后 accepted < 8（产率<3%）→ 提前 failed，不再烧 3840 帧
│
├─ [1] generate：固定 4096 raw（2×2048 轮）
│    ├─ AvgFlow 64M，Euler 100 步，uniform，batch 64→32→16
│    ├─ seed_r = fold_in(key(job_seed), r)；np.random.seed(job_seed ^ 0x5EED)
│    └─ 写 round_r/raw.xyz + round_r/manifest.json
│
├─ [1b] stereo filter（CPU，轻量）
│    ├─ AssignStereochemistryFrom3D + FindPotentialStereo(cleanIt)
│    ├─ 只比较目标中心（排除 N）与 E/Z；不匹配先整体镜像再判
│    └─ 丢弃不可救援帧；写 accepted.xyz + stereo.jsonl；yield = accepted/4096
│
├─ [2] relax：只对 accepted 帧（xTB GFN2 opt normal，1 线程/构象，20 并发）
│    ├─ 每个构象独立目录；失败先 --cycles 500 重试 1 次
│    └─ 保留 xtbopt.xyz + 能量；其余临时文件清理
│
├─ [3] dedup：重原子、对称性感知 RMSD < 0.5 Å，能量升序贪心
│
├─ [4] select：E ≤ E_min + 6.0 kcal；升序；截断 1000（F2 cap）
│    └─ 若 accepted < 128 → 该 species failed（low_stereo_yield），不产出坏系综
│
├─ [4b] thermo（默认 top100，可选 all）
│    ├─ HF-3c SP（ORCA，1 core/job，20 并发）
│    ├─ xTB GFN2 --bhess normal --enso（298.15 K，sthr=50，imagthr=-100）
│    ├─ G = E_HF3c + G_RRHO；相对 ΔG + Boltzmann 布居 + G_conf
│    └─ 写 thermo.json；失败按 defer 标 thermo_incomplete
│
├─ [5] best：热化学完整时 G-min，否则电子最低 → best_conformer.xyz
│    └─ L4 single_point（HF-3c）照旧跑 best
│
└─ [6] evidence + cleanup + release GPU lease
```

### 3.2 阶段职责与产物

| 阶段 | 输入 | 输出 | 失败策略 | 典型耗时（68 原子） |
|---|---|---|---|---|
| 0 preflight | obligation、config、graph species | `preflight.json` | 任一硬门禁失败 → species failed（无回退） | <10 s（不含首次 JAX 初始化） |
| 0b 产率探针（可选） | 前 256 帧 | `probe.json` | 产率 <3% → 提前 failed | 生成 256 帧约 1.5–2 min |
| 1 generate | mapped SMILES、4096、seed | `round_r/raw.xyz`、`round_r/manifest.json` | OOM 降 batch；NaN → 丢帧；整轮失败重试 | 2×2048 ≈ 21 min |
| 1b stereo filter | raw.xyz + 目标立体集合 | `accepted.xyz`、`stereo.jsonl`、yield | 单帧异常丢弃；accepted<128 → failed（§0.5.2） | 4096 帧约 20–60 s |
| 2 relax | accepted.xyz | `opt/<conf_id>/xtbopt.xyz`、`energies.jsonl` | 先 `--cycles 500` 重试 1 次；失败率>5% → failed | accepted×9.15 s/20 ≈ 0–31 min |
| 3 dedup | 优化后构象 | 唯一盆地列表 | 只影响 select，不单独失败 | 1–3 min |
| 4 select | 唯一盆地 | `candidates.xyz`、`candidates.energies`（6 kcal 电子，内部） | 保留<20 → failed；accepted<128 → failed | 秒级 |
| 4b thermo | 6 kcal 候选（top100/all） | `conformers.xyz`（只含成功 G 帧）、`conformers.energies`、`thermo.json` | 成功 G 帧<20 → failed；失败>5% → `thermo_incomplete`（只留成功 G 帧） | 68 原子 top100 ≈20 min；all ≈1.5–2 h |
| 5 best | `thermo.json` 或第 1 帧 | `best_conformer.xyz` | 无 | 秒级 |
| 6 evidence | 全部 | `qc_asset` 证据 | — | 秒级 |

### 3.3 为什么拆成两个 job（2026-12-07 定稿）

- **集群资源**：GPU 任务只做 AvgFlow，不跑 xTB/ORCA；CPU 任务不申请 GPU。GPU 卡时不被 GFN2/热化学占用。
- **重算边界**：GPU 重算只重生成 raw；CPU 重算复用 raw；thermo 重算复用 6 kcal 候选。等价于把“重算”做成 stage 级能力。
- **F2 契约**：CPU job 仍叫 `conformer_search`，F2 的 `conformer_job_types` 不动；`conformer_generate` 只作为上游 provenance。
- **缓存失效**：CPU job_key 在计划层含 GPU job_key + `recompute_epoch`；GPU 重算 → epoch 变 → CPU key 变；执行时再校验 raw manifest hash。
- **依赖**：CPU job 缺 raw 时 `waiting_dependency`，不失败、不占 lease；GPU 完成后 resume 即可。

### 3.4 与 CREST 的逐项对齐

| CREST 路径 | AvgFlow 路径 | 必须一致的点 |
|---|---|---|
| `crest_conformers.xyz`（按能量升序） | `conformers.xyz`（按 G 升序） | 第一帧 = G-min；注释第一个数是 G_total hartree；6 kcal 电子候选另存 `candidates.xyz` |
| `crest.energies`（kcal/mol 第二列） | `conformers.energies` | 只用于交叉校验，格式保持“序号 + 相对 kcal/mol” |
| CREGEN 去重（RMSD） | 重原子对称性感知 RMSD < 0.5 Å | 同样的 0.5 Å 判据 |
| `--ewin 10`（现状） | 定稿 `E ≤ E_min + 6.0` | 6 kcal 对齐 CENSO-lite 的 CREST ewin=6；电子能口径 |
| GFN2 相对能 | GFN2 opt 后的相对能 | 同方法、同气相 |
| 最佳构象 = 第一帧 | 最佳构象 = 第一帧 | 下游几何索引一致 |

### 3.5 自适应生成（备选，已被 §0.5 的固定 4096 否决）

> 以下仅作为“为什么不做自适应/8192”的否决理由保留，不进入本次实现。

基准报告的“最低能构象首现”分布：中位 343、均值 1108、最晚 7872——但这是**原始帧**口径，且只统计“构型正确的那一半”。过滤后应按“有效帧”重新理解。

推荐策略（所有计数都指**过滤后 accepted 帧**）：

- 先做 **256 帧标定**（§3.1 [0b]）：产率 < `min_yield`（0.35）→ 直接回退 CREST，不进入放大；0.35–0.6 → 按实测产率放大；>0.6 → 正常；
- 目标 `accepted_target`：`active_species` 4096，`product` 2048（均可配；上限 8192）；
- `round_raw_size = 2048`（原始帧）；首轮按标定产率估 N_r，之后用滚动产率修正；
- `min_rounds = 2`；`patience_rounds = 2`：连续两轮既无新增 ≤3 kcal 盆地、最低能改进又 <0.1 kcal，才停；
- `max_raw_conformers = 16384`；若到上限仍未饱和，资产写 `saturated: false`；
- 标定产率 < 0.35 的物种（如 039_1 这类 3 中心 + E/Z）不进入放大——加大 N 不会修复“模型看不到手性”这个结构性问题，只会烧 GPU。
- 目标可按科学需求降级：只关心最低能/排序 → accepted 512–1024（034_1 在 K=32 就命中最低能）；要回收全部 CREST ≤1 kcal 盆地 → accepted 4096 量级（034_1 的缺失盆地在原始 #4120 才出现，039_1 在 #467）。

按报告 + 产率数据估算：单手性中心、无 E/Z 的物种（如 034_1/003_1）产率≈1，4096 有效 ≈ 4096 原始；含 E/Z 的物种产率≈0.5–0.64，需要 6–8k 原始；052_1 这种双中心 + 局部反转的产率≈0.79。平均原始/有效比约 1.3–2.0（低产率物种已被标定回退，不参与平均）。

盆地回收实测（coverage-probe，前 K 帧直接 GFN2 精修）：034_1 的全局最低能在 K=32 命中，但 13 个 CREST ≤1 kcal 盆地要 K≈4096 才收全（缺失盆地的原始首现 #1319/#4120）；039_1 的全局最低能在 K=192 命中、6 个盆地 K≈512 收全（缺失盆地 #467）。所以“4096 有效帧”是**全盆地**目标，不是最低能目标。

### 3.6 去重（dedup）到底在做什么

一句话：**把“又回到同一个能量盆地”的构象合并成一个代表，只留能量最低的那个。** 它去的是重复，不是多样性；低能盆地一个都不会因为 dedup 被删掉（删的是同一盆地的重复成员）。

**为什么必须做**：AvgFlow 生成 4096 个起点，GFN2 opt 后很多会收敛到同一个局部极小。实测 034_1 的 600 个优化构象只对应 **430 个不同盆地**（0.5 Å 判据），039_1 的 400 个对应 **307 个**。不 dedup 的话，F2 的 `hit_ratio`、`n_valid_conformers`、能量均值都会被“同一盆地的不同起点”按比例灌水。

**算法（能量升序贪心）**：

```text
kept = []
for conf in sorted(conformers, key=energy):        # 低能先来，保证每个盆地留最低的
    if all(rmsd(conf, k) >= 0.5 Å for k in kept):  # 与所有已保留代表都不同盆地
        kept.append(conf)
    if len(kept) == 1000: break                    # 对齐 F2 cap
```

**“对称性感知”是什么意思**：同一个构象，如果苯环翻转 180°、tBu 的甲基互换、Si 上两个相同苯基互换，原子编号不同但化学上是同一个盆地。普通 Kabsch 会把它算成 0.6–0.9 Å；`RDKit GetBestRMS` 会枚举分子图的对称置换，取所有对应关系里的最小 RMSD，所以这些情况会判成 ~0 Å。**不做对称性感知，去重会严重失效**（基准报告里也踩过：无对称判据会把覆盖度低估约 3 倍）。

**只看重原子**：H 的旋转（甲基、tBu）不构成新盆地；重原子 RMSD 才是化学上有意义的判据。

**为什么在 opt 之后做、不在 raw 上做**：raw AvgFlow 帧两两最近邻 RMSD 最小 0.62 Å、中位 1.86 Å——没有近重复，提前 dedup 既省不了 xTB，还可能把“同一盆地的不同起点”误删，损失信息。opt 之后才出现大量“收敛到同一极小”的重复。

**效率**：不做预筛就是 O(n²) 次 `GetBestRMS`；实测 323k 次精确对齐约 146 s（两物种合计）。工程上用重原子距离矩阵的 L∞/排序距离向量做预筛，只有通过预筛的才做精确 `GetBestRMS`。

**它不是什么**：

- 不是能量窗：能量窗（定稿 ≤ min+6 kcal）决定“留哪些能量范围”，dedup 决定“同一盆地留几个”；
- 不是立体化学过滤：立体过滤在 opt 之前，按目标构型丢帧；dedup 在 opt 之后，按几何盆地合并；
- 不是 raw 去重：raw 没有近重复，先 dedup 会丢信息；
- 不是“只留 1000 个最好的”：dedup 后的集合再按能量升序截断到 1000（F2 cap），截断才是数量上限。

**0.5 Å 的来历**：与 CREST/CREGEN 的盆地判据、基准报告的 COV-R 判据一致；阈值太大（如 1.0 Å）会把两个相邻盆地合并，太小（如 0.25 Å）会把同一盆地的不同环 puckering 当成两个。

### 3.7 热化学层：HF-3c SP + xTB mRRHO（stage 5，参考 CENSO-lite）

CENSO-lite 的做法（`censo_lite.py:350-440`）：CREST/GFN2 系综 → B97-3c SP（全部）→ xTB GFN2 `--bhess --enso` mRRHO（全部）→ `G_rank = E_B97-3c + G_RRHO` → Boltzmann 布居 / `G_conf` → 最终 2.5 kcal / max 10 代表。L4 现在要的是同一套“自由能排序”层，只是电子能换成 HF-3c、几何来自 AvgFlow+GFN2。

**边界**：既然只保留 thermo pool，就不存在 G/E 混排。最终 `conformers.xyz` 就是 **thermo pool**（默认 top100，`all` 时最多 1000），全部帧都有 G，按 G 升序、注释写 `G_total`；6 kcal 里没进 thermo pool 的帧**直接丢弃**，不再写给 F2。`best_conformer.xyz` 取 G-min。这样 F2 读到的每一帧都是同一方法栈的自由能，语义干净；代价是 F2 的 `n_valid_conformers` 从“最多 1000”降到“top100（或 all）”，特征分布会变，pilot 必须重新对比/训练。

#### 3.7.1 两种 scope

| scope | pool | 成本（68 原子，20 核） | 适用 |
|---|---|---|---|
| `top100`（默认） | GFN2 电子能最低的 100 个（若 6 kcal 内不足 100，取全部） | HF-3c ~10 min + mRRHO ~9 min ≈ **20 min/物种** | 生产默认 |
| `all` | 6 kcal 内全部唯一盆地，`max_thermo`（默认 1000）封顶 | ~600–1000 个 → **1.5–2.5 h/物种** | 基准/小分子/关键物种 |

CENSO-lite 本身是 `all`；`top100` 是近似，依据见 §3.7.5 的 034_1 实测。

#### 3.7.2 步骤

1. 从 stage 4 的 6 kcal、去重后的系综取 pool（`top100` 或 `all`）。
2. **HF-3c SP**：ORCA，气相，`HF-3c`，1 core/job，20 concurrent；解析 `FINAL SINGLE POINT ENERGY`。
3. **xTB mRRHO**：`--gfn 2 --bhess normal --enso`，气相，298.15 K，`sthr=50`，`imagthr=-100`，1 core/job，20 concurrent；解析 `xtb_enso.json["G(T)"]`。
4. 校验：HF-3c 能量存在；mRRHO `success`；`number of imags` 为 0（若有虚频，先加 `--cycles 500` 重优化，仍失败则排除）；所有成功项方法栈一致。
5. `G_i = E_HF3c,i + G_RRHO,i`；相对 `ΔG`；`calculate_ensemble_thermodynamics` 算 `Z_rel`、Boltzmann 布居、`G_conf`。
6. **只保留有自由能的帧**：`conformers.xyz` = 成功算出 G 的 thermo pool 帧（`top100` 或 `all`），按 G 升序，注释写 `G_total`；没进 pool 的帧、以及 thermo 失败的帧全部丢弃。`best_conformer.xyz` = G-min。若成功 G 帧 < `min_retained`（20）→ failed；若部分失败但 ≥20，则只保留成功帧并标 `thermo_incomplete`（**不回退电子系综**）。
7. 失败策略：`defer`（默认，CENSO-lite 同款）——失败率 ≤5% 时排除失败项、继续算布居，标 `thermo_incomplete`；>5% 或方法栈不一致 → 不做布居，回退电子排序并标 `quality_tier="thermo_incomplete"`。`strict` 则任一失败即 species failed。

#### 3.7.3 `thermo.json` 契约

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

`qc_asset` evidence 增加：

```json
"thermochemistry": {
  "enabled": true, "scope": "top100", "status": "complete",
  "electronic_method": "HF-3c", "thermo_method": "GFN2-xTB SPH+mRRHO",
  "ranking_formula": "E_HF3c + G_RRHO", "temperature_k": 298.15,
  "n_pool": 100, "n_mrrho_ok": 98, "n_rejected": 2,
  "best_thermo": "conf_0001", "best_electronic": "conf_0001",
  "best_geometry_source": "thermo"
}
```

`conformer_ensemble` 现在写的是自由能：`energy_method="HF-3c + GFN2-xTB mRRHO"`、`energy_basis="hf3c_plus_mrrho"`、`n_conformers` = 成功 G 帧数（top100 时 ≤100）。6 kcal 电子候选放 `candidates.xyz`，不进 F2。`single_point` 继续在 `best_conformer.xyz` 上跑 HF-3c；如果 `best_geometry_source="thermo"` 且 pool 已算过该几何，可在二期改成复用 `thermo.json` 的 HF-3c 能量，首期先重跑（~15 s）保持契约简单。

#### 3.7.4 成本实测

| 项 | 68 原子 | 47 原子 |
|---|---:|---:|
| HF-3c SP（1 core） | 58 s/构象；100 个 @20 并发 ≈ 10 min | ~30–40 s/构象；100 个 ≈ 6 min |
| xTB mRRHO（GFN2 bhess） | 65 s/构象；100 个 @20 并发 ≈ 9 min | 25 s/构象；100 个 ≈ 3 min |
| **top100 合计** | **≈ 20 min/物种** | **≈ 9 min/物种** |
| **all（~700 个）** | **≈ 1.5–2 h/物种** | **≈ 0.5–0.8 h/物种** |

mRRHO 是主成本；`HF-3c` 与 `mRRHO` 都按 1 core/job 并行，20 路是这台机器的拐点。

#### 3.7.5 034_1 实测：top100 够不够？

150 个 034_1 构象（GFN2 电子跨度 4.19 kcal，全部在 6 kcal 内），逐个算 HF-3c SP + mRRHO：

| 指标 | 结果 |
|---|---|
| mRRHO `G(T)` 跨度 | **3.38 kcal**（同一方法栈内不可忽略） |
| HF-3c vs GFN2 电子能秩相关 | Spearman **0.848** |
| 自由能 `G = E_HF3c + G_RRHO` 跨度 | 8.73 kcal |
| 自由能最低点 | GFN2 电子排名第 **1**、HF-3c 排名第 2 |
| 电子 top100 覆盖的 Boltzmann 布居 | **99.5%** |
| 布居 >1% 且在电子 top100 之外的构象 | **0** |
| 布居 >1% 的最大电子排名 | 25 |
| 自由能 top100 与电子 top100 重叠 | 88/100（12 个新面孔，但布居都很小） |

结论：**top100（按 GFN2 电子）足以覆盖自由能布居的 99%+**，生产默认用它；`all` 用来做基准/验证。注意这是 034_1 一个物种，13 物种 pilot 要复核；HF-3c 与 GFN2 的 0.848 秩相关说明“只用 GFN2 电子选 best”不够，但 top100 的自由能层能纠正。

**代价**：最终 `conformers.xyz` 只保留这 100 个有 G 的帧，F2 的 `n_valid_conformers≈100`、`hit_ratio` 分母也是 100；和 CREST 的 1000 帧电子系综相比，特征分布会变。pilot 必须把“重算基线/重训”列入计划，不能直接拿旧电子能阈值套。

#### 3.7.6 与 CENSO-lite 的差异

| 项 | CENSO-lite | 本设计 L4 |
|---|---|---|
| 几何 | CREST/GFN2-ALPB | AvgFlow + GFN2 气相 |
| 电子能 | B97-3c/CPCM | **HF-3c/气相** |
| 热化学 | xTB GFN2 SPH+mRRHO（全部） | 同，`top100` 或 `all` |
| 排序 | `E_B97 + G_RRHO` | `E_HF3c + G_RRHO` |
| 预筛 | 无（全部进 mRRHO） | 6 kcal 电子窗；top100 是额外近似 |
| 最终选择 | 2.5 kcal / max 10 代表 | best by G；F2 系综不截断（≤1000） |
| 失败 | strict/defer | defer 默认 + `quality_tier` |

---

## 4　数据契约

### 4.1 目录布局

```text
<run_dir>/work/jobs/<obligation_id>/
├── preflight.json
├── round_0000/
│   ├── raw.xyz                  # 多帧，AvgFlow 原始几何，AddHs(mapped) 原子序
│   ├── accepted.xyz             # 通过立体化学过滤（含整体镜像救援）的帧
│   ├── stereo.jsonl             # 每帧：ok/mirrored/n_centres/n_inverted/ez_ok/reason
│   └── manifest.json            # seed/batch/n_steps/耗时/坐标 hash/产率
├── round_0001/...
├── opt/
│   ├── conf_000000/
│   │   ├── in.xyz
│   │   ├── xtbopt.xyz
│   │   └── xtb.out              # 只保留尾部，或失败时保留全量
│   └── ...
├── energies.jsonl               # 每行：conf_id, round, status, E_hartree, wall_s, rc
├── basins.json                  # 去重后的盆地：能量、代表构象、成员数
├── decision.json                # 每轮是否继续、停止原因、曲线
├── candidates.xyz               # 6 kcal 电子候选（内部），≤1000 帧
├── candidates.energies          # 6 kcal 候选的相对电子能
├── conformers.xyz               # 最终系综 = 有 G 的帧，按 G 升序，≤100（all 时 ≤1000）
├── conformers.energies          # "idx  rel_G_kcal" 每行
├── best_conformer.xyz           # G-min
└── generation_manifest.json     # 汇总：模型、checkpoint sha、GPU、种子、统计
```

### 4.2 `conformers.xyz`

- 只含**成功算出自由能**的帧：`top100` 时 ≤100 帧；`all` 时 ≤1000 帧；
- 顺序：`G = E_HF3c + G_RRHO` 升序；
- 注释行：`"{G_total_hartree:.8f}  G(HF-3c+xTB mRRHO)  conf={i}"`，**第一个 token 必须是 G_total**；
- 原子序：与 `mapped_smiles` 的 `Chem.AddHs` 序一致（见 §4.5）；
- `energy_method` 写 `HF-3c + GFN2-xTB mRRHO`，`energy_basis` 写 `hf3c_plus_mrrho`。

### 4.3 `conformers.energies`

```text
0   0.000
1   0.083
2   0.151
...
```
第二列是相对最低能的 kcal/mol；F2 只用它做“首帧是否最低”的校验。

### 4.4 `qc_asset` evidence（在现有字段上增量）

```json
{
  "natoms": 68,
  "converged": true,
  "synthetic": false,
  "engine": "avgflow",
  "engine_actual": "avgflow",
  "generator": {
    "model": "avgflow_64m",
    "checkpoint_path": "/abs/path/avgflow_64m.pkl",
    "checkpoint_sha256": "…",
    "n_steps": 100,
    "solver": "euler",
    "t_schedule": "uniform",
    "batch_size": 64,
    "device": "gpu:0",
    "jax_version": "0.5.0",
    "job_seed": 123456789,
    "np_random_seed": 123451737,
    "n_seeds_raw": 4096,
    "n_accepted": 4096,
    "yield": 1.0,
    "quality_tier": "normal",
    "rounds": [
      {"round": 0, "seed": 123456789, "n_raw": 2048, "n_accepted": 2048,
       "batch": 64, "wall_s": 630.1, "raw_sha256": "…", "accepted_sha256": "…"},
      {"round": 1, "seed": 987654321, "n_raw": 2048, "n_accepted": 2048,
       "batch": 64, "wall_s": 641.8, "raw_sha256": "…", "accepted_sha256": "…"}
    ]
  },
  "relaxation": {
    "method": "GFN2-xTB",
    "opt_level": "normal",
    "n_optimized": 4096,
    "n_failed": 2,
    "failure_fraction": 0.0005,
    "wall_s": 2100.0,
    "workers": 40
  },
  "conformer_ensemble": {
    "geometry_file": "work/jobs/<id>/conformers.xyz",
    "energy_file": "work/jobs/<id>/conformers.energies",
    "energy_method": "HF-3c + GFN2-xTB mRRHO",
    "energy_basis": "hf3c_plus_mrrho",
    "n_conformers": 100,
    "n_seeds_raw": 4096,
    "n_accepted_stereo": 4096,
    "n_optimized": 4096,
    "n_unique_basins": 640,
    "n_retained": 100,
    "n_capped": false,
    "truncated": false,
    "retention_policy": "free_energy_only; window=6.0 kcal/mol; rmsd=0.5 A; thermo_pool=top100",
    "saturated": true,
    "atom_order": "identity"
  },
  "stereo": {
    "checked": true,
    "kind": "isomeric",
    "target_centres": [3, 8, 12],
    "target_ez_bonds": [],
    "excluded_centres": [2],
    "n_checked": 4096,
    "n_mirrored_rescued": 1990,
    "n_rejected": 0,
    "rejection_fraction": 0.0,
    "min_accepted": 128,
    "low_yield_ceiling": 512,
    "pass": true
  },
  "energy_source": "GFN2-xTB optimized conformers",
  "requested_engine": "avgflow",
  "fallback_reason": null
}
```

保持 dry-run 已有的 `n_conformers / n_retained / retention_rule / energy_window_kcal / deduplicate` 键，避免契约测试只认旧字段。

### 4.5 原子序与立体化学

**原子序已实测确认**：传 `mapped_smiles` 时，AvgFlow 输出序就是 `AddHs(MolFromSmiles(mapped_smiles))` 序；重原子保持 SMILES 解析序，H 追加在尾部。这与 `geometry.embed_species` 的 `AddHs(RemoveHs(...))` 序一致，**不需要任何置换**。

- 证据 1：`sp_row_034_1` 的 mapped 串 31 个重原子（map 1..31）+ 37 个 H；三种构造（`AddHs(raw)` / `AddHs(RemoveHs(raw))` / `geometry.py`）符号序列完全相同。
- 证据 2：用真实 GPU 产物按 `AddHs(smiles)` 键表算键长，4 物种 × 64 构象 × 全部化学键的最大偏差 0.287 Å；若存在置换，键长会立刻崩坏。
- **不要传 `species.smiles`**：它与 `mapped_smiles` 的解析序可以不同（`sp_row_034_product`：前者 `C,C,O,N,C…`，后者 `O,N,C,C,C…`），而 F2 的反应中心索引空间基于 mapped 序。
- 适配器仍要**自证**：调用方重算 `AddHs(RemoveHs(MolFromSmiles(mapped_smiles)))` 的符号表，与 launcher manifest 里的 `symbols` 逐位比较；不等则 fail loud（RDKit 版本漂移时绝不静默置换）。

**立体化学过滤器**（逐帧，生成后立即做）：

1. 目标集合从 isomeric `mapped_smiles` 提取：四面体中心（按 map number；**排除 N**，因为 `geometry.py:70-90` 的 `_relaxed_nitrogen_copy` 本来就不认 N 手性）+ E/Z 键。
2. `AssignStereochemistryFrom3D` → `FindPotentialStereo(cleanIt=True)` 清掉 Si(Ph)₂、tBu 这类假中心 → 只比较目标集合。
3. 不匹配先整体镜像（x→−x）再判；通过则保留镜像帧，否则丢弃。
4. 每帧记录 `{ok, mirrored, n_centres, n_inverted, ez_ok, reason}`；每轮汇总产率，驱动下一轮原始帧数。
5. `accepted < min_accepted`（128）→ 失败；`128–511` → `low_yield`。
6. 不要用 `post_hoc_flip_mol`：它对假手性原子恒定翻转，只能修整体镜像，修不了局部反转，也看不见 E/Z（详见 §2.4）。

**预检**：

- species 的 SMILES 若存在未指定的手性中心或 E/Z（`FindPotentialStereo` 返回 `NoSpecified`），先 `EnumerateStereoisomers` 枚举，或直接失败；不能把 E/Z 不同的分子混进同一系综。
- 单片段检查：AvgFlow 的 `SMILES_to_safeSMILES` 断言不含 `.`；L4 的 role 都是单 species，preflight 直接拒绝多片段。
- 元素白名单：`data_utils.py:45-48` 只认 35 种元素；不在表里的元素直接失败（`KeyError: 'Sn'`），不要等 JAX 抛。
- **只处理 natoms < 100 的体系**（本批最大 68，留有余量）。`data_utils.py:163,178` 在 `num_nodes >= 100` 时切到 ARPACK（随机起始向量、可能不可复现），所以用 **严格小于 100** 的上限，避免这条分支；同时 `max_n` 取 `natoms`，不 padding 到 200。超过时 diffrax 会抛 `Terms are not compatible with solver!`，看不出是原子数问题，必须预检。

---

## 5　配置契约（定稿；§0.5.5 为摘要）

全部方法/路径/资源进 `config/defaults.yaml`，不要在 stage 代码里写死。

```yaml
v5:
  avgflow:
    enabled: true
    repo: /path/to/avgflow                 # 官方代码仓库；不进公开仓库
    python: /path/to/venv/bin/python       # avgflow 专用 venv（jax 0.5.0）
    checkpoint: /path/to/avgflow_64m.pkl
    generation_config: /path/to/avgflow_64m_gen.yaml
    device: gpu                            # gpu | cpu（cpu 仅用于单测/小样本）
    batch_size: 64
    batch_fallbacks: [32, 16]
    n_steps: 100
    solver: euler
    t_schedule: uniform
    max_atoms_exclusive: 100   # natoms 必须 < 100（避开 ARPACK 分支）
    timeout_seconds: 5400                  # 单 species 单轮生成
    gpu_lease_seconds: 3600
    fallback_engine: null                  # 纯替换：绝不回退 CREST

  engine_versions:
    avgflow: "64M (ICML 2025)"              # 与既有 orca/crest/xtb 并列

  resources:
    xtb_ensemble_workers: 20               # 1 线程/构象；20 物理核实测略优于 40 线程 SMT
    gpu_devices: 1                         # 生成阶段独占；文件锁租约

  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      description: >-
        AvgFlow 64M conformer generation + GFN2-xTB relaxation/ranking +
        HF-3c single-point reference
      conformer_roles: ["active_species", "product"]
      jobs:
        conformer_search:
          engine: avgflow
          task: conformer_search
          method: GFN2-xTB                  # 精修/排序方法；GFNFF 不能替代（§2.3.1）
          solvent: ""
          solvent_model: ALPB
          energy_window_kcal: 6.0
          retention_rule: electronic_energy_only
          deduplicate: true
          parameters:
            generation:
              # 纯替换定稿：默认固定 4096 原始种子；budget_mode=accepted 时改为按产率放大
              budget_mode: raw
              n_seeds_raw: 4096
              n_accepted_target: 4096        # 仅 budget_mode=accepted 时生效
              round_raw_size: 2048
              max_raw_conformers: 4096
              early_abort_frames: 256        # 可选：前 256 帧产率 <3% 提前失败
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
              scope: top100                # top100 | all
              max_pool: 1000               # scope=all 时封顶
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
                failure_policy: defer      # strict | defer
              selection:
                basis: E_HF3c_plus_G_RRHO
                best_geometry: thermo      # thermo | electronic
                require_free_energy: true  # 最终 conformers.xyz 只接受有 G 的帧
                ensemble_energy_basis: free_energy
            stereo:
              require_explicit: true           # 未指定的手性/E-Z → 失败/枚举
              rescue_global_mirror: true
              exclude_nitrogen_centres: true   # 与 geometry._relaxed_nitrogen_copy 一致
              calibration: prefix_of_seeds     # 标定帧算在 4096 内，不额外生成
              min_accepted: 128
              low_yield_ceiling: 512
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

**job_key 必须覆盖新参数，且两张白名单都要加**：

- `profiles.py:147-171` 的 `_JOB_SPEC_FIELDS`：决定 `job_options` 里是否保留新键（漏加 = 真实执行时静默丢参）；
- `obligations.py:47-69` 的 `_JOB_SPEC_CACHE_FIELDS`：决定 `job_key` 是否包含新键（漏加 = 换模型/换构象数仍命中旧缓存）。

建议给两张表都加 `"parameters"`，`_resolve_job_spec` 对 Mapping 原样深拷贝，`contracts.hash_json` 负责稳定哈希；补一条“同化学、不同 `n_seeds_raw` / checkpoint → job_key 不同”的单测。`profile_id` 也要从 `v5_L4_crest_gfn2_hf3c_v1` 改成 `v5_L4_avgflow_gfn2_hf3c_v1`——它进 job_key（`obligations.py:287`），旧 CREST 资产不会复用，这是期望行为。

另外在 `v5.engine_versions` 加 `avgflow`（现在只有 orca/crest/xtb，`defaults.yaml:819-822`），否则 obligation 的 `engine_version` 为空，资产 provenance 会缺一块。

---

## 6　调度、恢复与失败

### 6.1 GPU 调度

- `v5.resources.gpu_devices: 1`；生成阶段用文件锁（`<out_dir>/.avgflow_gpu.lock`，`fcntl.flock`）拿租约，写完 `round_r/manifest.json` 后释放，精修阶段不占 GPU。
- 拿不到租约：job 记 `lease_busy`，由 `run_pending` 的既有 lease/retry 语义处理（不要忙等）。
- 一个 GPU 进程只允许一个；8 GB 下 batch 64 是实测值，OOM 依次降 32/16，仍 OOM 则失败。batch 阶梯不改变样本（同一 key 下前几帧差 ~2e-6 Å），只是吞吐旋钮，但 `batch_size` 要写进 manifest。
- **`model.max_n` 必须等于 loader 的 `max_n`**（`ConditionBlock` 用 `self.max_n` repeat 条件，`feature_factory.py:106,109`）；取 `natoms`（<100）最省算力，不要 padding 到 200。每个新 `nat` 编译 18–20 s；**同 `nat` 的物种不要 `clear_caches()`**，复用编译结果。
- 生产按 §0.4 拆成 `conformer_generate`（GPU）与 `conformer_search`（CPU）两个 job，分别提交到对应节点；开发机才用 `--class all` 在单节点顺序跑。
- 若同一节点同时跑，**不要**同时启动两个 GPU 进程；文件锁租约仍然保留。

### 6.2 恢复与续算

**已有框架（V5）**：`run_pending(resume=True)` / `rph-c run --resume` / `rph-c resume` 会按 `job_key` 复用已 done 的资产；SQLite `JobStore` 有 lease、attempt、failed/pending 状态，失败重试不覆盖 done 资产。V4 另有 `resume_policy: strict|recompute|use-existing-upstream` 和 `pipeline.state`。

**AvgFlow 工作流内部（P1/P2 实现）**：

- **GPU job（A）**：第 r 轮写 `raw_round_<r>.xyz` + `round_<r>.json`；`generation_manifest.json` 最后写，作为完成提交点。`--resume` 复用已完成轮，只补缺失轮；`--recompute generate` 忽略检查点。
- **CPU job（B）**：stereo 写 `accepted.xyz` + `stereo.jsonl`；GFN2 逐构象写 `opt/<conf_id>/xtbopt.xyz` + 能量；6 kcal/dedup 写 `candidates.xyz`；thermo 逐构象写 `thermo/<conf_id>/hf3c.out` + `xtb_enso.json`，最后写 `thermo.json`。`--resume` 逐项跳过；`--recompute search|thermo` 强制对应层。
- **缓存失效**：CPU job_key 在计划层含 GPU job_key + `recompute_epoch`；执行时校验 `generation_manifest.json` 的 raw hash，不一致标 stale/superseded。
- 原子写：先写 `.tmp` 再 `os.replace`；manifest/thermo.json 最后写，作为“阶段完成”的提交点。
- 重试：`run_pending` 的 `max_attempts=2` 保留；内部阶段自身只做轻量重试（单构象 1 次），避免指数级重复。
- 清理：成功构象只留 `xtbopt.xyz` + 失败日志；`charges/wbo/xtbrestart` 等删除。4096 构象的磁盘占用控制在 ~0.3 GB 内。

完整的“中断位置 → 检查点 → 重启行为 → 强制重算”矩阵见开发计划 §4.3。

### 6.3 失败矩阵（通用口径；纯替换下“回退 CREST”按 §0.5.2 改为硬失败/质量分级）

| 失败 | 检测 | 动作 |
|---|---|---|
| 无 GPU / CUDA 不可用 | preflight 里 `jax.default_backend() != "gpu"` | **exit 10**；纯替换下直接 failed，不回退 CREST |
| 生成 OOM | JAX `RESOURCE_EXHAUSTED` | batch 64→32→16 重试；仍失败 → **exit 11** |
| `natoms >= 100` | preflight | **exit 12**；不要等 diffrax 抛 `Terms are not compatible with solver!` |
| 权重路径/哈希不符 | preflight 存在性 + 字节数 + sha256 | **exit 13**；官方 config 写 `avgflow_64m_ckpt.pkl`，盘上是 `avgflow_64m.pkl`，必须显式配 |
| 元素不在白名单 | preflight `Symbol` | 失败（`KeyError: 'Sn'` 不可达）；35 元素白名单见 `data_utils.py:45-48` |
| 坐标非有限/原子数不符 | 读 XYZ 时校验 | 丢弃该帧并计数；异常帧 >1% → 整轮失败 |
| 单构象 xTB 不收敛/超时 | rc/能量缺失 | 先加 `--cycles 500` 重试 1 次（实测 2/1000 在 219 步不收敛、加 cycles 后收敛）；仍失败则排除；失败率 >5% → job 失败 |
| 过滤后 accepted < 128 | stereo 统计 | failed，reason=`low_stereo_yield`；128–511 标 `low_yield` 但 done |
| HF-3c SP 失败 | ORCA rc/无 `FINAL SINGLE POINT ENERGY` | 排除该项；pool 失败率 >5% → `thermo_incomplete`（defer）或 failed（strict） |
| mRRHO 失败 / 虚频 | `xtb_enso.json` 缺失或 `number of imags`>0 | 先 `--cycles 500` 重优化再算；仍失败排除；>5% → `thermo_incomplete` |
| 热化学方法栈不一致 | 不同 GFN/溶剂/温度混用 | 不做布居；`thermo_incomplete`，保留电子排序 |
| 成功 G 帧 < 20 | thermo 阶段 | job failed，不产出“看起来 done”的坏系综 |
| 超时 | job 总超时（默认 8 h） | 失败；已完成的 round/opt 保留，resume 续跑 |
| 磁盘不足 | 写前检查 | 失败；清理 tmp 后重试 |

**硬规则**：任何降级都不能把 `status` 写成 `done` 却只给部分系综；失败资产保留 `error` 和已完成的阶段文件，方便 resume。

---

## 7　成本模型

### 7.1 单物种（自适应口径）

以 68 原子为例（1070 Ti + **20 物理核**；**按 accepted 帧计，生成按产率 0.5 预算**；空载 opt 中位 9.15 s/构象，共享负载按 1.5–2× 计；40 线程 SMT 无收益，不单列）：

| 项 | 目标 accepted 4096（raw ~8192） | 目标 accepted 8192（raw ~16384） | 备注 |
|---|---:|---:|---|
| AvgFlow 生成 | 41 min | 82 min | 实测 log；产率 1.0 时减半 |
| GFN2 SP（可选校验） | 1.2 min | 2.4 min | 0.35 s/构象，20 并发 |
| GFN2 opt（20 核，空载） | 31 min | 62 min | 9.15 s/构象 |
| GFN2 opt（20 核，共享负载） | 47–62 min | 93–125 min | 30 并发实测 ~2.3× 慢 |
| 去重/选择 | 1–3 min | 2–5 min | 322k 次精确 RMSD 约 108 s（两物种合计） |
| HF-3c SP | 12–17 s | 12–17 s | 实测 |
| **合计（空载 / 预算）** | **~1.2 h / 1.8–2.1 h** | **~2.5 h / 3.5–4.2 h** | |

自适应后 active species 平均按 accepted 6144 估：空载 ~1.9 h、预算 ~2.8–3.8 h；product 目标 2048 按 raw 4096：空载 ~0.6 h、预算 ~0.9–1.2 h。产率 1.0 的物种（单手性中心、无 E/Z）可再省约 1/3 生成时间。

### 7.2 一条边 / 全批

- 一条边 ≈ 1 个 active species（accepted ~6144）+ 1 个 product（accepted ~2048）≈ **2.5 h 空载 / 3.7–5.0 h 预算（20 核）**。
- 11 条边、按 2 物种/边：**27 h 空载 / 40–55 h 预算（20 核）**。若机器有 40 个物理核（本机是 20 核 + SMT），可再降约 40%。
- 对照：现状 CREST 13 物种 55.1 h，全批 58–98 h；最坏单物种 12.6 h。AvgFlow 方案的优势是**方差小**（每个物种都有上界），不是每个物种都更快。
- 双 job 后 GPU 占用：每物种约 21 min（4096 raw）；24 物种 GPU 队列约 8–9 h。CPU 队列约 1.5–1.8 h/物种（top100），24 物种约 36–43 h；两条队列可并行，GPU 不等待 CPU。
- **定稿 4096 raw 口径**：每 species 约 0.9 h 空载 / 1.2–1.5 h 预算（68 原子、产率 1.0）；24 species 约 17–24 h（20 物理核），详见 §0.5.4。

### 7.3 存储

- raw 4096 帧 ≈ 15 MB；优化后 4096 × ~5 KB ≈ 20 MB；日志清理后 <100 MB/物种。整批 <5 GB。

---

## 8　验证与验收

### 8.1 离线回放（不重跑 GPU，最先做；按 §0.5 的 4096 raw 口径）

用 `.ds_scratch/bench/*.npy` 每个物种取**前 4096 原始帧**（定稿口径），**先跑立体化学过滤**，再跑“精修 + 去重 + 保留 + 选 best”，与 CREST L4 系综比。过滤后有效帧数由产率决定（如 039_1 约 780），回放报告必须写清“用了多少有效帧”和 `quality_tier`。

| 指标 | 门槛 |
|---|---|
| 立体化学过滤产率（有效/原始） | 034_1/003_1 ≥0.95；052_1 ≥0.7；039_1 预期 ~0.19（accepted ~780 → `normal`，不回退） |
| 全局最低盆地命中（RMSD<0.5 Å，有效帧口径） | 13/13 |
| CREST ≤1 kcal 盆地召回（按 target N 评估） | 每物种 ≥90%，平均 ≥95% |
| 最低 GFN2 能（AvgFlow 精修 vs CREST） | AvgFlow ≤ CREST + 0.2 kcal；更低更好 |
| 最终 `conformers.xyz` | 每帧都有 G；`top100` 时 20–100 帧，`all` 时 20–1000 帧 |
| F2 `n_valid_conformers` | = 成功 G 帧数（top100 时 20–100） |
| F2 特征漂移（preorg / hit_ratio / span） | **只报告、不硬套旧电子能阈值**；能量口径已改为 G，训练前必须重算基线/重训 |
| 热化学完整性 | HF-3c/mRRHO 成功率 ≥95%；最终 `n_imag=0` |
| top100 布居覆盖率（vs all，3 个 pilot 物种） | ≥98% |
| `thermo.json` 契约 | schema 校验通过；`population_sum≈1`；失败项有 reason |

**coverage-probe 已实测的回收曲线**（前 K 帧直接 GFN2 精修，再用对称感知 RMSD<0.5 Å 对 CREST ≤1 kcal 盆地）：

| K（原始帧） | 034_1 命中 | 039_1 命中 |
|---:|---:|---:|
| 32 | 2/13 | 2/6 |
| 256 | 6/13 | 5/6 |
| 512 | 10/13 | — |
| 600 | 11/13（84.6%） | — |
| 400 | — | 5/6（83.3%） |

- 全局最低能盆地：034_1 在 K=32 命中（比 CREST 最低高 0.013 kcal）；039_1 在 K=192 命中（比 CREST 最低低 1.88 kcal，倾向 CREST 漏盆地）。
- 要回收**全部** ≤1 kcal 盆地，034_1 的两个缺失盆地原始首现在 #1319/#4120，所以需要 K≈4096 量级；039_1 的缺失盆地在 #467，K≈512 足够。**target 4096 是为“全盆地”买的保险；只关心最低能/排序时可以降到 512–1024。**
- F2 的 1000 帧上限不损失低能盆地：CREST 系综里所有 ≤1 kcal 帧都在前 27/15 帧内。
- 精修对盆地归属有增益：034_1 raw 600 帧只命中 6/13，精修后 11/13；039_1 raw 384 帧 3/6，精修后 5/6。

### 8.2 端到端

- `row_039`、`row_051`：`rph-c plan --level L4` → `rph-c run --real` → `rph-f` F2；检查 `qc_asset` 完整、F2 无 `conformer_ensemble_unreadable`、特征与旧 CREST 资产对比。
- 用 `rph-c resume` 验证：kill 在 opt 中途，重跑只补缺失构象，不重新生成。
- 无 GPU 机器：验证清晰失败（纯替换，不回退 CREST）。

### 8.3 GPU 冒烟 / 确定性

- 3 个物种 × 512 构象：验证 preflight、batch fallback、manifest、原子序、立体化学过滤。
- **确定性**：同一 `job_key` + seed 跑两次，能量逐构象差 ≤1e-4 hartree；达不到就记录 `deterministic: false`，验收用能量容差而不是 hash。种子必须同时覆盖 JAX key 与 `np.random`（PE 符号在 `data_utils.py:189` 随机翻号）；建议 `job_seed = sha256(run|obligation|species|model|n_steps)[:8]`、轮次用 `fold_in`，`np.random.seed(job_seed ^ 0x5EED)`。
- 记录 GPU 型号、驱动、jax/jaxlib/cuDNN 版本到 `generation_manifest.json`；记录 `batch_size`（降级会改变浮点结合顺序，不保证逐位一致）。

### 8.4 测试清单

| 测试 | 方式 |
|---|---|
| adapter 命令构造/解析/超时/OOM 降 batch | mock `subprocess`，不跑真 GPU |
| 原子序 identity / 不匹配时的 reorder / 失败 | 小分子 + 已知映射 |
| 立体化学过滤（mirror、E/Z、未指定） | 合成构象 |
| xTB 批量 runner（成功/失败/超时/续跑） | mock `XTBRunner.optimize` |
| 去重（对称性、0.5 Å、能量升序、cap 1000） | 合成构象集 |
| 最终 `conformers.xyz` 被 F2 读取 | 构造 asset + evidence，调 `collect_conformer_ensemble` |
| 计划/job_key：改 `parameters` 必须换 key | 单测 `hash_json`；`profiles.py` 与 `obligations.py` 两张白名单都要断言 |
| `engine_version` 对 conformer 资产不是 ORCA | 断言 asset.engine/engine_version |
| 端到端 dry-run + real（mock） | 复用 `tests/v5_fixtures/planning`，monkeypatch `qc_jobs.run_conformer_search/run_single_point` |
| 修 dry-run 假阳性 | `test_v5_planning.py:1778` 拆成 dry-run 与 real 两套断言；real 不应出现 `per_conformer/ranked`（除非实现 scope） |

CI 目前只跑 4 个 V4 文件（`.github/workflows/ci.yml:45-50`），V5 新测试不会被 gate。建议加一个 `v5-contract` step：AGENTS.md 列的 6 个 V5 测试文件 + 本次新增的 `test_v5_conformer_engines.py`、`test_v5_avgflow_adapter.py`、`test_v5_l4_real_mocked.py`。这些都必须是 mock/合成数据，不依赖 GPU/ORCA/xTB。

---

## 9　实施计划

| 阶段 | 内容 | 交付 | 估时 |
|---|---|---|---|
| P0 | `scripts/v5/avgflow_generate.py`（专用 venv，load 一次 ckpt，批量 species，**直接写多帧 XYZ**，不落 pickle）+ `rph_core/utils/avgflow_interface.py`（subprocess 边界、超时、OOM、哈希、GPU preflight） | 可独立生成 `raw.xyz`；离线回放脚本 | 1–2 d |
| P1 | `qc_jobs.run_conformer_search`（engine 分派）+ `qc_jobs.run_xtb_ensemble`（opt/sp）+ `xtb_runner` 补 `--sp` 与“每帧独立 work_dir” + `utils/conformer_ensemble.py`（纯排序/窗口/去重/写 XYZ）+ `rph_core/v5/planning/conformer/avgflow.py`（round/dedup/select/evidence） + executor 分支 + 配置 + 两张 job_key 白名单 | L4 单物种可跑通 | 2–3 d |
| P1.5 | `utils/thermo_ensemble.py`（pool 选择、HF-3c SP fan-out、mRRHO fan-out、G/布居、`thermo.json`）+ `qc_jobs.run_single_point` 批量复用 | stage 5 可跑 top100 | 1–2 d |
| P2 | F2 兼容验证、`qc_asset` 证据、离线 13 物种回放、row_039/051 端到端 | 验收报告 | 1–2 d |
| P3 | 批次 preflight gate、低产率分级（128/512）、GPU lease、批跑 pilot | 可批量 | 1–2 d |

**文件地图**：

| 文件 | 动作 |
|---|---|
| `scripts/v5/avgflow_generate.py` | 新增（在 avgflow venv 里跑；写 `raw.xyz` + `manifest.json`，不落官方 pickle） |
| `rph_core/utils/avgflow_interface.py` | 新增（subprocess/哈希/超时/GPU preflight；**不得 import jax/flax**，主环境没有这些依赖） |
| `rph_core/utils/qc_jobs.py` | 新增 `run_xtb_ensemble`（opt/sp）与 `run_hf3c_ensemble`；`run_single_point` 保持 ORCA-only |
| `rph_core/utils/xtb_runner.py` | 补 `--sp` 原语；支持每帧独立 work_dir（`xtbopt.xyz` 名固定，不能共用） |
| `rph_core/utils/conformer_ensemble.py` | 新增纯函数：能量窗、对称性 RMSD 去重、排序、多帧 XYZ 写出（无 subprocess） |
| `rph_core/utils/thermo_ensemble.py` | 新增：HF-3c SP + xTB mRRHO 的批量编排、G/布居计算、`thermo.json`（纯聚合，不直接 subprocess） |
| `rph_core/v5/planning/conformer/__init__.py`、`generate.py`、`refine.py` | 新增：GPU job（AvgFlow + raw）与 CPU job（stereo/GFN2/6 kcal/thermo/G-only 系综） |
| `rph_core/v5/planning/executor.py` | 两个 job 分派：`conformer_generate` → GPU 编排；`conformer_search` → CPU 编排；engine/version 取自 obligation |
| `rph_core/v5/planning/profiles.py` | L4 计划两条 job；`parameters` 进 `_JOB_SPEC_FIELDS`；profile id/描述；`conformer_roles` 的 L4 守卫 |
| `rph_core/v5/planning/obligations.py` | `parameters` 进 `_JOB_SPEC_CACHE_FIELDS`；obligation 加 `resource_class` |
| `rph_core/v5/contracts.py` | `JOB_TYPES` 加 `conformer_generate`；L4 描述改为 AvgFlow + HF-3c |
| `config/defaults.yaml` | `v5.avgflow`、两个 job、GPU/CPU 资源、`engine_versions.avgflow` |
| `.github/workflows/ci.yml` | 新增 V5 contract 测试 step |
| `tests/test_v5_avgflow_adapter.py`、`test_v5_stereo_filter.py`、`test_v5_conformer_ensemble.py`、`test_v5_thermo_ensemble.py`、`test_v5_conformer_engines.py`、`test_v5_l4_two_jobs.py`、`test_v5_l4_real_mocked.py` | 新增 |
| `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`、`C_gap.md` | 更新 L4 口径 |

**不要做的事**：

- 不要在 stage/planning 模块里直接 `subprocess.run`（走 `utils` 边界）；
- 不要用 SP、FF 预优化或 loose opt 省精修；
- 不要把 3.1 GB 权重提交进公开仓库；
- 不要改 F2 的 cap/能量语义去“适配”新引擎；
- 不要在失败时把部分系综标成 `done`。

---

## 10　决策记录

**已定（2026-12-06）**：

- **纯替换**：L4 不再调用 CREST，`fallback_engine: null`。
- **4096 raw**：每个 species 固定 4096 个原始种子，不按产率放大、不做单物种特调。
- **`top100` 热化学**：默认只对 GFN2 电子最低的 100 个做 HF-3c + mRRHO；`all` 保留为可选。
- **034_1 的 12/13 临界**：不特殊处理；pilot 到 12/13 就按 12/13 记录。
- **只考虑有自由能的帧**：`conformers.xyz` = 成功算出 G 的 thermo pool 帧（`top100` 或 `all`），按 G 升序、注释写 G_total；没进 pool 或 thermo 失败的帧全部丢弃，不回退电子系综。`best_conformer.xyz` = G-min；成功 G 帧 <20 → failed。配置 `selection.require_free_energy: true`、`ensemble_energy_basis: free_energy`。
- **原子序**：喂 `mapped_smiles`，自研 launcher 直接写 XYZ，零回映。
- **质量分级**：accepted <128 failed；128–511 `low_yield`；≥512 normal（阈值可配）。
- **热化学失败**：默认 `defer`；只保留成功 G 帧并标 `thermo_incomplete`。
- **双 job 拆分**：`conformer_generate`（GPU）→ `conformer_search`（CPU）；`resource_class` 调度；`--recompute generate|search|thermo|all`。

**仍需确认（不阻塞 P0/P1）**：

1. **L4 SP 是否补齐 `ranked_retained_conformers`**：现状只跑 best。首期建议保持“best 一条”；扩 per-conformer SP 前要先改 F3 的 `sources.py` 取能规则（按 `asset_id` 字典序取第一，不是取最低）。
2. **最终保留 1000**：与 F2 cap 对齐；要更多高能盆地必须同时改 F2 cap。
3. **权重/venv 路径**：本机固定目录（推荐）还是运行传参？
4. **是否把 `engine=avgflow` 写进 ML 元数据**：建议只作 provenance，不作特征；pilot 后看是否按引擎分层。
5. **CI 是否加 V5 gate**：推荐加；否则新测试只在本地跑。

---

## 附录 A---

## 附录 A　本机补充实测原始数字

| 实验 | 样本 | 结果 |
|---|---|---|
| SP vs opt 秩相关 | `row_034_1` 200 构象 | Spearman 0.566；SP 跨度 12.5 kcal（99%），opt 跨度 7.35 kcal |
| SP≤3 预筛召回 | 同上 | 真低能 98 个，召回 41（42%） |
| GFN2 opt 耗时 | 同上 | 中位 18.3 s、均值 20.6 s、p90 33 s（1 线程，68 原子） |
| GFN2 SP 耗时 | 同上 | 0.35 s/构象（1 线程） |
| MMFF 预优化 | 50 构象 | 时间不变；40% 换盆地；\|ΔE\| 均值 1.32 kcal |
| `--opt loose` | 30 构象 | 快 2.2×；\|ΔE\| 均值 0.88 kcal、最大 3.5 kcal |
| 原始构象近邻 RMSD | 20 构象 | 最小 0.62 Å、中位 1.86 Å → 无近重复可省 opt |
| 重原子对称性 RMSD | 31 重原子 | ~1 ms/对（含对称置换） |
| 立体化学/手性 | 034_1 / 003_1 / 052_1 各 256 帧 | 全对 126/123/99；整体镜像 130/133/104；局部反转 0/0/53 → 产率 100%/100%/79% |
| E/Z 一致性 | 003_1 / 006_1 / 032_1 各 256 帧 | 163 / 128 / 129 帧与目标一致（≈50–64%） |
| 原子序（键长反证） | 4 物种 × 64 帧 × 全部化学键 | 平均偏差 0.023 Å、最大 0.287 Å → `AddHs(mapped)` 序成立 |
| CPU 生成 | 68 原子、100 步 | ≈26 s/构象；8192 帧 ≈59 h → 不能作生产后端 |
| 精修后最低能 vs CREST | 034_1 前 600 帧 | 高 0.013 kcal（基本找回全局最低） |
| 精修后最低能 vs CREST | 039_1 前 400 帧（正确 E/Z 子集） | **低 1.88 kcal** → CREST 可能漏了更低盆地；验收不能只卡“不高于 CREST” |
| 3 中心 + E/Z 产率 | 039_1 400 帧 | 全对 52 / 全反转 62 / 局部反转 286；手性产率 14.3%，叠加 E/Z 后约 19% |
| 精修后盆地回收 | 034_1 前 600 帧 | 11/13 CREST ≤1 kcal 盆地；全局最低 K=32 命中；缺失盆地 raw 首现 #1319/#4120 |
| 精修后盆地回收 | 039_1 前 400 帧 | 5/6 CREST ≤1 kcal 盆地；全局最低 K=192 命中；缺失盆地 raw 首现 #467 |
| 优化后多样性 | 034_1 / 039_1 | 430/600、307/400 个不同盆地（0.5 Å）→ raw 去重省不了精修 |
| xTB 收敛 | 1000 帧 | 首轮 998/1000；2 个 219 步不收敛，`--cycles 500` 后收敛 |
| 并发扩展 | 同一 40-job 批次 | 20 workers 25.6 s vs 40 workers 28.5 s（0.90×）→ 20 路是拐点 |
| GFNFF opt + GFN2 SP | 034_1 100 构象 | 1.27 s/构象；Spearman 0.58；\|Δrel\| 均值 1.32 kcal → 不能排序 |
| GFNFF 预优化 + GFN2 opt | 同上 | 13.8 s vs 直接 18.1 s；26% 落到不同盆地 → 不能替代 |
| 直接 GFN2 opt | 同上 | 9.15 s 空载；相对能基准 |

复现目录：`.ds_scratch/avgflow_wf_probe/`（`sample_results.json`、`optlevel_results.json`、`accel_results.json`）；立体化学与原子序证据见 `.ds_scratch/avgflow_wf_probe/adapter/` 与 `ADAPTER_MEMO.md`。

## 附录 B　备选方案对比

| 方案 | 做法 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| A（推荐） | 两个 job（GPU 生成 + CPU 精修/热化学），GFN2 opt 全部 | GPU 卡时不被 CPU 占用、可分别重算 | 多一套依赖/调度 | 采用 |
| B | AvgFlow 生成 + GFN2 **SP** 排序 | 快 10× | 秩相关 0.57，系统性错杀 | 否决 |
| C | AvgFlow + FF/loose 预筛，再 GFN2 opt 少量 | 省 opt | 换盆地/能量偏差大 | 否决 |
| D | 拆成 generate/relax 两个 job | 更细 resume | 契约/计划/F2 改动大 | 二期可选 |
| E | AvgFlow 只做预筛，CREST 精修 | 质量最稳 | 没有真正替换 CREST，且 CREST 仍会爆时间 | 不采用（本次纯替换） |
| F | 用 reflow 2 步生成 512 再精修 | 生成 20 s | 512 覆盖仅 57.5% | 仅适合“快速探路”，不适合 L4 正式数据 |

---

*本设计以 `qc_asset.v1` 与 F2 现有消费方式为硬约束；任何偏离都应先改契约文档与测试，而不是在 stage 代码里打补丁。*
