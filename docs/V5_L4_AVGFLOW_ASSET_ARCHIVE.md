# V5 L4 × AvgFlow 64M 资产档案（保留 / 审计 / 复原）
> **2026-12-11 storage note**：本机 scratch/probe 目录（`.ds_scratch/bench/`、
> `.ds_scratch/avgflow_wf_probe/`、`pipcache/` 等）已在计算目录清理中删除；小体积报告
> 保留在 `.v5_local/_archive/ds_scratch_docs/`。AvgFlow 代码/checkpoint/venv
> （`.ds_scratch/avgflow/`、`.ds_scratch/envs/avgflow/`）保留，`engine: avgflow` 仍可运行。
> 下文的 `.ds_scratch/...` 路径记录的是 2026-12-05 的原始状态。


> **性质**：只读归档文档，不是当前默认口径的 runbook。它把「AvgFlow 64M 驱动的 V5 L4 构象生成」这一整套代码、配置、数据契约、实测产物与基准证据冻结下来，供以后恢复、审计与复现。
>
> - 归档对象：`conformer_generate`（GPU，AvgFlow 64M）+ `conformer_search`（CPU，GFN2-xTB / HF-3c / mRRHO）两 job 链，以及其上游 AvgFlow 适配器与下游 `qc_asset.v1` / F2 交接。
> - 归档基线：仓库 `HEAD = e9a77ea`（`feat(v5): product-first PEB scan with TS saddle gates`，2026-12-08 21:07:44 +0800）。**本档中所有 `file:line` 行号均指该 commit**，除非另标「工作树」。
> - 写作时间：2026-12-08 23:30 +0800。
> - 写作时仓库状态：默认口径已在**本会话工作树**中切到「CREST GFN-FF 生成 → GFN2 tight 精修 → GFN2 电子能排序 → 最低者 ORCA r2SCAN-3c」；该切换**尚未提交**（`git status`：9 个 `M` + 1 个 `?? rph_core/v5/planning/conformer/crest_generate.py`），因此**没有切换 commit hash**。`HEAD` 本身仍是 AvgFlow 默认。
> - 关键结论：AvgFlow 的代码路径（`avgflow_interface.py`、`avgflow_generate.py`、`qc_jobs.run_conformer_generate` 的 avgflow 分支、GPU 四文件契约）在切换中**原样保留**，只把 L4 `conformer_generate` 的 `engine`/`resource_class`/参数换成 CREST；切回方式见 §8。
>
> 引用约定：`path:line` = 仓库相对路径与行号；`manifest` = 该目录下 `generation_manifest.json` 的字段；「实测」= 本机 `.v5_local/` 下真实产物；「文档」= 设计/审计/基准报告里的陈述（可能未复算，冲突见 §10）。

---

## 1. 一句话定位、状态与时间线

**一句话定位**：L4 的构象「搜索」由 AvgFlow 64M（NVIDIA ICML 2025，SO(3)-averaged flow matching + reflow，JAX/Flax nnx）在 GPU 上直接生成，生成结果经 GPU 侧立体化学 gate 变成 `accepted.xyz`，再由 CPU job 做 GFN2-xTB 精修、对称性去重、6 kcal 电子候选与 HF-3c + GFN2-mRRHO 自由能系综，最终以 `conformers.xyz` / `best_conformer.xyz` 交给 F2 与 L4 单点。

### 1.1 关键提交与时间线

| 时间（+0800） | 事件 | 证据 |
|---|---|---|
| 2026-12-05 | AvgFlow 官方仓库、4 个 checkpoint、generation config 落到本机 `.ds_scratch/avgflow`、`.ds_scratch/envs/avgflow` | 目录 mtime；`.ds_scratch/avgflow/.git` HEAD `5cca12f` |
| 2026-12-05～12-06 | 13 物种 × 8192 构象基准、适配器/立体化学/覆盖率探针 | `.ds_scratch/AVGFLOW_BENCHMARK_REPORT.md`、`.ds_scratch/avgflow_wf_probe/` |
| 2026-12-07 | 设计定稿「纯替换 + 双 job（GPU 生成 / CPU 精修）」 | `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` §0.4/§0.5；`docs/V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md` |
| 2026-12-08 12:15 | `b577110`：GPU 自适应 stereo gate（target 256 / raw 上限 16384 / 逐轮检查点）落盘 | `git log`；`docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` §0.5.6、§0.5.6（含真实 LSF 验证） |
| 2026-12-08 21:07 | `e9a77ea`：本档案基线 HEAD | `git rev-parse HEAD` |
| 2026-12-08 23:26～23:29 | 本会话并行实施默认口径切换：CREST GFN-FF 生成 + GFN2 tight + 电子能排序 + r2SCAN-3c SP（工作树未提交；23:26 时仅 `qc_interface.py` 有改动，23:29 时 9 个 `M` + 1 个 `??` 已就位） | 写作期间两次 `git status` 对比；`git diff -- config/defaults.yaml` |

### 1.2 归档时的「默认」与切换后保留的内容

| 项 | `HEAD e9a77ea`（归档基线） | 工作树（2026-12-08 23:30，未提交） |
|---|---|---|
| L4 profile_id | `v5_L4_avgflow64m_gfn2_hf3c_v1`（`config/defaults.yaml:949`） | `v5_L4_crest_gfnff_gfn2_r2scan3c_v1`（工作树） |
| `conformer_generate.engine` | `avgflow`，`resource_class: gpu`（`:962-965`） | `crest`，`resource_class: cpu`，`method: GFN-FF`（工作树） |
| 生成停止条件 | 自适应 `target_accepted=256`，raw 上限 `16384`，每轮 2048（`:972-974`） | 一次 CREST 搜索（`--ewin 10`）+ GFN-FF 6 kcal 预选 + `target_accepted=256` 下限（工作树） |
| CPU 口径 | `retention_rule=free_energy_only`，`opt_level=normal`，HF-3c + GFN2-mRRHO 自由能（`:989-1041`） | `retention_rule=electronic_energy_only`，`opt_level=tight`，无热化学（工作树） |
| L4 排序单点 | ORCA HF-3c（`:1042-1052`） | ORCA r2SCAN-3c / DefGrid3（工作树） |
| AvgFlow 代码 | `rph_core/utils/avgflow_interface.py` 等 | **全部保留、未改**（`git status` 中该文件无改动）；`qc_jobs.run_conformer_generate` 保留 `engine: avgflow` 分支 |
| `v5.avgflow` 配置块 | `enabled: false` + 本机路径（`:822-836`） | 同左，未改（默认关闭，需本机覆盖后才可跑） |

**切换的「时间点」的准确表述**：切换发生在本会话内、`HEAD e9a77ea` 之后的工作树（2026-12-08 夜间，见 §1.1）；由于未提交，仓库层面「默认已切换」的生效时间点**无法用 commit 证明**，只能以工作树 + 本档记录为准（未验证：切换 commit hash 尚不存在）。

### 1.3 资产可提交性（为什么必须有这份文档）

| 资产 | 位置 | 是否进 git | 证据 |
|---|---|---|---|
| AvgFlow 代码仓库 | `.ds_scratch/avgflow/`（origin `NVIDIA-BioNeMo/avgflow`，HEAD `5cca12f`） | 否 | `.git/info/exclude:7`（`.ds_scratch/`） |
| checkpoint（4 个，合计 3.1 GB） | `.ds_scratch/avgflow/checkpoints/` | 否 | 同上；权重许可证 NVIDIA Open Model License（`.ds_scratch/avgflow/model_card/model_card.md`） |
| uv/venv | `.ds_scratch/envs/avgflow/` | 否 | 同上 |
| 实测 run 产物 | `.v5_local/` | 否 | `.gitignore:78`（`.v5_local/`） |
| 基准 npy / 探针 | `.ds_scratch/bench/`、`.ds_scratch/avgflow_wf_probe/` | 否 | `.git/info/exclude:7` |
| 本仓库内的代码/配置/文档 | `rph_core/`、`config/`、`docs/`、`tests/`、`scripts/` | 是 | — |

因此：**本档 + 仓库代码 + 公开文档是唯一可提交的恢复依据；权重与 `.v5_local` 产物必须按 §3/§7 重新获取或从本机拷贝。**

---

## 2. 架构：两 job、四文件契约、门禁

### 2.1 数据流（ASCII）

```text
                       V5 plan（rph-c plan --level L4）
                       obligations.py: 每个 (species, role) 展开
                       conformer_generate -> conformer_search -> single_point
                       （depends_on 顺序链；roles 默认 active_species + product）
                                        |
                    +-------------------+-------------------+
                    |                                       |
        [Job A] conformer_generate                [Job B] conformer_search
        resource_class = gpu                      resource_class = cpu
        engine = avgflow                          engine = xtb
        （GPU 只做生成，绝不启动 xTB/ORCA）          （CPU 做精修/排序/热化学）
                    |                                       |
        preflight（路径/元素/单片段/原子数/立体）           读 accepted.xyz + manifest
                    |                                       （无第二次 raw gate；
        AvgFlow 64M 自适应生成                               旧的 raw.xyz 才回退 raw gate）
        round_0000/ ... round_N（每轮 2048）                  |
        每轮后 stereo gate + 镜像救援                          GFN2-xTB opt（normal）
        accepted >= 256 即停；raw 上限 16384                  |
                    |                                       无条件 post-opt stereo 复检
        写四文件（原子写，manifest 最后）                       |
                    |                                       symmetry-aware RMSD 去重（0.5 Å）
                    +------ accepted.xyz + manifest ------>  6 kcal 电子候选
                                                            HF-3c SP + GFN2-mRRHO
                    （CPU 资产不再复制 raw 种子库）             -> G = E_HF3c + G_RRHO
                                                            conformers.xyz / best_conformer.xyz
                                                                     |
                                                            [single_point] HF-3c（ORCA）
                                                                     |
                                                              F2（rph_features）读
                                                              conformers.xyz + energies
```

说明：
- 上图的「四文件」= `raw.xyz` / `accepted.xyz` / `stereo.jsonl` / `generation_manifest.json`（外加 `decision.json`、`avgflow.log`、`round_*/` 诊断件）。
- `conformer_generate` 不写能量、不写 `conformer_ensemble`，F2 不读它（`rph_core/v5/planning/executor.py:187-192` 明确把 `conformer_generate` 排除在 `_GEOMETRY_PRODUCING_JOB_TYPES` 之外）。
- 下游 F2 只读 `conformer_search` 资产（`profiles.py:55-69` 的 `EXPECTED_ARTIFACTS`；`conformer_search` 的 `input_xyz/opt_xyz/log` 三件套 + extra files）。

### 2.2 每步输入 / 输出 / 门禁

| 步骤 | 执行位置/代码 | 输入 | 输出 | 门禁与失败语义 |
|---|---|---|---|---|
| 计划 | `obligations.py:573-600`、`profiles.py:99-118` | graph、L4 profile、roles | 3 条 obligation/role：generate→search→SP | `resource_class` 只影响调度，不进 `job_key`（`profiles.py:187-189`） |
| GPU preflight | `avgflow_interface.py:124-185` | species、`v5.avgflow`、`target_accepted` | `natoms/symbols/checkpoint_sha256` | `enabled=false`、路径缺失 → `avgflow_13:avgflow_disabled/...`；`natoms>=100`、元素不在 35 元素表、多片段、未指定立体 → `avgflow_12:*` |
| 自适应生成 | `scripts/v5/avgflow_generate.py:250-633` | mapped SMILES、`max_raw`、`target_accepted`、`round_size`、seed | 每轮 `round_XXXX/{raw.xyz,manifest.json}`；合并四文件 | 每轮后 stereo gate；`accepted>=target` 即停；到 `max_raw` 仍不够 → exit 14 → `low_stereo_yield` |
| 边界校验 | `avgflow_interface.py:355-639` | 子进程、launcher 产物 | `qc_asset` payload | 符号表逐位比对；`n_frames<=max_raw`；`n_accepted<=n_frames`；`n_accepted>=target`；accepted 帧数=manifest；raw hash / accepted hash 可复算 |
| 执行分派 | `executor.py:1780-1860` | obligation | GPU `JobOutcome` | 失败也保留 `raw.xyz/accepted.xyz/stereo.jsonl/manifest` 诊断件（`:1809-1817`） |
| CPU 输入解析 | `executor.py:1862-1930` | `depends_on` 的资产 | `accepted.xyz`（优先）或 `raw.xyz` | 新式 GPU 资产缺 `accepted.xyz` → 报错，**不回退 raw**（`:1898-1905`）；输入 hash 不符 → 报错（`:1920-1929`） |
| 上级 manifest 复检 | `conformer/refine.py:159-204`、`:495-571` | `generation_manifest.json` | `generator` evidence + 接受帧包装 | `prefiltered=True` 时只消费 `accepted_sha256`，raw gate 标 `stage="gpu"`；`n_accepted<256` → `low_stereo_yield`（`:601-608`） |
| GFN2 精修 | `refine.py:610-653`、`qc_jobs.py:446-552` | accepted 帧（逐帧独立目录） | `opt/<conf_id>/xtbopt.xyz`、`energies.jsonl` | 失败先 `--cycles 500` 重试 1 次；失败率 >5% → `relaxation_failed` |
| post-opt 立体复检 | `refine.py:679-717`、`stereo_filter.py:748-788` | 优化后坐标 | `stereo.jsonl` 追加 post_opt 记录 | 无条件执行；pass_rate <0.95 → `post_opt_stereo_failure`；<0.99 警告 |
| 去重与 6 kcal | `refine.py:724-785`、`conformer_ensemble.py:349-442` | 优化构象 | `basins.json`、`candidates.xyz/energies` | `n_retained<20` → `insufficient_candidates`；`truncated` = 窗口内盆地数 < 去重后盆地数 |
| 热化学 | `refine.py:820-837`、`thermo_ensemble.py` | 6 kcal 候选（top100 + hit guard） | `thermo.json`、`conformers.xyz`、`best_conformer.xyz` | 成功 G 帧 <20 → failed；部分失败 → 只留成功 G 帧 + `thermo_status=incomplete`；最终逐帧 100% stereo 断言（`:843-855`） |

### 2.3 关键门禁语义

| 门禁 | 值 | 语义 | 来源 |
|---|---|---|---|
| `target_accepted` | 256 | GPU job 停止条件：立体合法帧数达到即停轮；CPU job 硬下限同值 | `config/defaults.yaml:972, 1000`；`avgflow_interface.py:608-621`；`refine.py:477, 601-608` |
| `max_raw_conformers` | 16384（=8×2048） | 安全上限，不是目标；到上限仍 <256 → exit 14 / `low_stereo_yield` | `config/defaults.yaml:973`；`avgflow_interface.py:616-621` |
| `round_raw_size` | 2048 | 每轮原始帧数；seed 逐轮 +131 | `config/defaults.yaml:974`；`avgflow_generate.py:354, 420` |
| mirror rescue | `rescue_global_mirror: true` | 整体镜像后重判，通过则**把镜像后坐标**写入 `accepted.xyz` | `config/defaults.yaml:977`；`stereo_filter.py:183-186, 681-745` |
| low_stereo_yield | exit 14 / failure_type | GPU 或 CPU 任一侧合法帧不足 | `avgflow_interface.py:45, 616-621`；`qc_jobs.py:425-436`；`refine.py:601-608` |
| `min_accepted` / `low_yield_ceiling` | 256 / 512 | CPU 侧：<256 failed；256–511 `low_yield`；>=512 `normal` | `refine.py:207-214, 477-479`；`config/defaults.yaml:1000-1001` |
| post-opt stereo | 无条件 | 配置 `post_opt_check=false` 会被忽略并警告 | `refine.py:479-485` |
| 最终 stereo 闭环 | 100% | 对 `thermo_result.frames` 逐帧 `evaluate_frame(..., rescue_global_mirror=False)` | `refine.py:843-855` |
| 原子序 | identity | launcher 输出 = `Chem.AddHs(MolFromSmiles(mapped_smiles))` 序，零置换 | `avgflow_interface.py:104-121`；设计 §4.5 |

---

## 3. 模型与运行环境

### 3.1 模型规格

| 项 | 值 | 来源 |
|---|---|---|
| 名称/规模 | AvgFlow 64M DiT（扩散 Transformer + pair-biased attention） | `.ds_scratch/avgflow/model_card/model_card.md`；`docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md:340-346` |
| 方法 | SO(3)-Averaged Flow-Matching + reflow，ICML 2025（arXiv:2507.09785） | `.ds_scratch/avgflow/README.md`；`docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md:342` |
| 参数量 | **63,978,978**（EMA） | `.v5_local/adaptive_smoke/avgflow.log`（`Loaded checkpoint from 900, number of parameters: 63978978`）；`AVGFLOW_BENCHMARK_REPORT.md:31` |
| 架构配置 | `node_raw_feat_dim=75, pe_dim=32, graph_feat_dim=5, cond_dim=196, n_edge_type=5, edge_type_emb_dim=126, node_dim=576, n_heads=12, n_layers=10, n_registers=10` | `scripts/v5/avgflow_generate.py:36-47`（`_BASE_CFG`） |
| 采样 | Euler，`n_steps=100`，`t_schedule=uniform`，`batch_size=64`（fallback 32/16） | `config/defaults.yaml:828-833`；launcher CLI |
| 输入/输出 | 输入 isomeric `mapped_smiles`；输出仅坐标（无能量/频率） | `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md:340-346` |
| 训练分布 | GEOM-Drugs；本批含 Si/TBS 保护基，属分布外 | `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md:344` |
| 元素表 | 35 元素（H…Bi，见代码）；不在此表直接 preflight 失败 | `avgflow_interface.py:33-39` |
| 适用上限 | `natoms < 100`（严格）；`>=100` 会触发 AvgFlow 内部 ARPACK 分支（随机起点） | `avgflow_interface.py:172-177`；设计 §2.1/§4.5 |
| 许可证 | 权重 NVIDIA Open Model License；源码 Apache 2.0；**不得进公开仓库** | `.ds_scratch/avgflow/model_card/model_card.md`；设计 §2.5 |

### 3.2 checkpoint / 生成配置（哈希用于 job_key 与复现）

| 资产 | 绝对路径 | 大小 | sha256 | 证据 |
|---|---|---|---|---|
| 64M checkpoint | `/home/xieningke/RPH/.ds_scratch/avgflow/checkpoints/avgflow_64m.pkl` | **950,429,730 B ≈ 906.4 MiB** | `a1fbf112733b1c57459595c4396bd8675f2343553c7bbe2a26deace24973da00` | `sha256sum` 实测；manifest `checkpoint_sha256` |
| generation config | `/home/xieningke/RPH/.ds_scratch/avgflow/config/generation_config/avgflow_64m_gen.yaml` | 1,162 B | `c70222905ff5ad89404d1d63c56b442b8b445a15b95a5c59cea3d81cfa590d99` | `sha256sum`；manifest `generation_config_sha256` |
| 官方仓库 | `.ds_scratch/avgflow/`，origin `https://github.com/NVIDIA-BioNeMo/avgflow.git`，HEAD `5cca12f`（2026-01-08） | — | — | `git log` / `git remote -v` |
| 其余 3 个权重（52M / 52M-reflow / 52M-distill） | 同目录 | 775–778 MB 各 | 未登记（本档只用 64M） | `ls -l`；`fetch_ckpts.sh` |

注意：
- `avgflow_64m_gen.yaml` 里的 `checkpoint_path: ./checkpoints/avgflow_64m_ckpt.pkl` 与实际文件名 `avgflow_64m.pkl` 不同；launcher 用 `--checkpoint` 显式传入，**yaml 里的路径不参与加载**（`scripts/v5/avgflow_generate.py:253-254, 277-299`）。这是历史配置残留，勿据此找文件。
- `generation_config` 的哈希会参与 job_key（`profiles.py:426-430`）：替换 yaml（路径不变）也会使 GPU job 失效并重跑。
- 官方 config 的 model 段（`feat_dim 75, pe_dim 32, node_dim 576, n_heads 12, n_layers 10, n_registers 10` 等）与 launcher `_BASE_CFG` 一致；yaml 的 `batchsize: 32`、`max_n: 200` 只是训练期取值，launcher 用 `max_n=natoms`（`avgflow_generate.py:93, 98`）。

### 3.3 运行环境

| 项 | 值 | 来源 |
|---|---|---|
| Python | 3.11.18（venv） | `.ds_scratch/envs/avgflow/bin/python -V` |
| venv | `/home/xieningke/RPH/.ds_scratch/envs/avgflow/bin/python` | `config` 里本机 `python` 字段；真实 `run_config.yaml:602` |
| JAX | 0.5.0，`jax.default_backend()=gpu`，`CudaDevice(id=0)` | `.ds_scratch/envs/avgflow/bin/python -c "import jax..."` 实测 |
| 框架 | Flax nnx（`nnx.Rngs` / `nnx.split` / `nnx.merge`） | `avgflow_generate.py:84-103` |
| RDKit | 2024.03.5（与 AvgFlow venv 同环境） | `AVGFLOW_BENCHMARK_REPORT.md:177` |
| GPU | NVIDIA GTX 1070 Ti，8192 MiB（Pascal sm_61），driver 580.178.04 | `nvidia-smi` 实测；报告 §2 头部 |
| 主环境关系 | 主仓库**不 import JAX/Flax**；一切经 subprocess → `scripts/v5/avgflow_generate.py` | `avgflow_interface.py:1-14`；设计 §3.2 |
| 单物种一进程 | 生产建议；13 物种同进程曾 OOM（第 4 个物种后 RESOURCE_EXHAUSTED），拆 4+9 跑 | 设计 §6.1；`AVGFLOW_BENCHMARK_REPORT.md` 未直接写，来源为设计引用的 `bench_run.log` |

### 3.4 日志、锁与 resume

| 机制 | 实现 | 证据 |
|---|---|---|
| GPU 文件锁 | `<lock_dir>/.avgflow_gpu.lock`，`fcntl.flock(LOCK_EX\|LOCK_NB)`；锁目录通常为 run 根（当 job 在 `<out>/work/jobs/<id>` 时回退三层），否则 job 目录 | `avgflow_interface.py:522-537` |
| 锁冲突语义 | 非阻塞抢锁失败 → `AvgFlowError(EXIT_OOM=11, "gpu_busy")`（注意：不是独立的错误码） | `avgflow_interface.py:531-537` |
| 子进程日志 | stdout+stderr 全量写 `<job>/avgflow.log`；launcher 末行打印 `{"status":"complete",...}` | `avgflow_interface.py:549-553`；实测日志 |
| 逐轮检查点 | `round_XXXX/raw.xyz` + `round_XXXX/manifest.json`（`avgflow_round.v1`：round/seed/np_seed/n_raw/batch/wall_s/symbols/natoms/raw_sha256/complete） | `avgflow_generate.py:216-247` |
| resume | launcher 启动时先扫 `round_XXXX`：`complete && n_raw==take && symbols 相同 && seed 相同 && raw_sha256 相同` 才复用；只生成缺失轮 | `avgflow_generate.py:155-213, 348-359` |
| 完成提交点 | 合并后的 `generation_manifest.json` 最后原子写；`complete = target<=0 or n_accepted>=target` | `avgflow_generate.py:551, 595-598` |
| 输出原子性 | `.tmp` + `os.replace`（xyz / manifest / decision 都是） | `avgflow_generate.py:64-68, 227-246` |
| 整 job 复用 | `_manifest_matches` 校验 complete / n_frames≤max / n_accepted≥target / symbols / smiles / ckpt / config 哈希；再复算 raw/accepted 哈希与 accepted 帧数 | `avgflow_interface.py:317-353, 418-464` |
| 超时 | `v5.avgflow.timeout_seconds`（HEAD 10800；真实 LSF run_config 里是 5400） | `config/defaults.yaml:835`；`.v5_local/real_task_test/row_036_adaptive/run_config.yaml:615` |
| 轮次 seed | `job_seed = int(sha256(run_id,obligation_id,species_id)[:8],16)`；round seed = `job_seed + 131*r`；np seed = `(job_seed ^ 0x5EED) + r` | `avgflow_interface.py:188-204`；`avgflow_generate.py:354, 420-421` |
| 「确定性」定位 | 轮内同 batch 下前几帧差 ~2e-6 Å（batch fallback 只影响吞吐，不改变样本）；未承诺 bitwise 复现 | 设计 §6.1 |

---

## 4. 配置清单（逐键语义）

> 以下为 `HEAD e9a77ea` 的 `config/defaults.yaml` 原文键。切换后的工作树值见 §1.2 / §8。

### 4.1 `v5.avgflow`（`:822-836`）

| 键 | HEAD 值 | 语义 / 读取位置 |
|---|---|---|
| `enabled` | `false` | 总开关；false 时 `preflight` 直接 `avgflow_13:avgflow_disabled`（`avgflow_interface.py:132-134`）。**仓库默认关闭，必须本机覆盖。** |
| `repo` | `""` | AvgFlow 官方仓库本机路径；`preflight` 要求目录存在（`:135-141`） |
| `python` | `""` | AvgFlow venv 的 python；用于 subprocess |
| `checkpoint` | `""` | 64M `.pkl` 路径；存在性 + sha256 进 preflight/evidence |
| `generation_config` | `""` | 采样 yaml；存在则算 sha256 进 job_key 与 manifest；缺文件 → `generation_config_missing` |
| `device` | `gpu` | 传给 launcher；`cpu` 只用于单测/小样本（设计 §5.2 注释） |
| `batch_size` | 64 | 首批 batch |
| `batch_fallbacks` | `[32,16]` | OOM 时依次降批；降级后 batch 写进 manifest |
| `n_steps` | 100 | Euler 步数 |
| `solver` | euler | ODE solver |
| `t_schedule` | uniform | 时间表（uniform 时 `t_p` 不生效） |
| `max_atoms_exclusive` | 100 | 严格 `<`，避开 ARPACK 分支 |
| `timeout_seconds` | 10800 | 子进程超时；超时映射 `avgflow_11:timeout`（`avgflow_interface.py:545-546`） |
| `gpu_lease_seconds` | 3600 | **未被任何代码读取**（grep `gpu_lease_seconds` 只命中 config 与本档）；锁实际按「整个生成 subprocess」持有。见 §9.6 |

### 4.2 `v5.engine_versions` / `v5.resources` / `v5.planning.conformer`

| 键 | HEAD 值 | 语义 |
|---|---|---|
| `engine_versions.avgflow` | `"64M (ICML 2025)"` | 仅 provenance 标签：进入 obligation 的 `engine_version`（`obligations.py:527`）；`engine_version` 本身**不在** `_JOB_SPEC_CACHE_FIELDS`（`obligations.py:47-75`），job_key 的变化来自 `engine` 字段（avgflow↔crest） |
| `engine_versions.crest/xtb/orca` | 3.0.2 / 6.7.1 / 6.1.1 | 同左；切回 AvgFlow 不影响 |
| `resources.total_cores` | 20 | 计划宽度与 xTB worker 数来源 |
| `resources.cores_per_worker` | 20 | 默认每 worker 核心 |
| `resources.max_workers` | 1 | 串行；同一 `--out` 同时只允许一个 `run_pending` |
| `resources.lease_seconds` | 32400 | job 级租约（≥8 h CPU job）；与 `gpu_lease_seconds` 不同层 |
| `resources.journal_mode` | WAL | SQLite；NFS 共享盘应改 DELETE（设计 §6.1） |
| `planning.conformer.retention_rule` | `free_energy_only` | L4 job spec 覆盖同名键；全局默认值只影响缺省分支（`profiles.py:455-460`） |
| `planning.conformer.energy_window_kcal` | 6.0 | 全局缺省；L4 job spec 同值 |
| `planning.conformer.deduplicate` | true | 同上 |

### 4.3 `v5.levels.L4.jobs.conformer_generate`（`:962-978`）

| 键 | HEAD 值 | 语义 |
|---|---|---|
| `engine` | `avgflow` | 决定 `qc_jobs.run_conformer_generate` 走 GPU 分支（`qc_jobs.py:399-443`） |
| `task` | `conformer_generate` | job_type 名称（`contracts.JOB_TYPES` 已含，`contracts.py:130-141`） |
| `resource_class` | `gpu` | 调度类；不进 job_key |
| `parameters.model` | `avgflow_64m` | 仅标签；interface payload 默认同值 |
| `parameters.target_accepted` | 256 | GPU 自适应停止目标 + CPU 硬下限 |
| `parameters.max_raw_conformers` | 16384 | 硬上限 |
| `parameters.round_raw_size` | 2048 | 每轮大小 |
| `parameters.stereo.require_explicit` | true | 未指定手性/ E-Z → preflight 失败 |
| `parameters.stereo.rescue_global_mirror` | true | 整体镜像救援（写镜像坐标） |
| `parameters.stereo.exclude_nitrogen_centres` | true | N 中心排除；已定义 N 中心由 preflight 拒绝 |

### 4.4 `v5.levels.L4.jobs.conformer_search`（`:979-1041`）

| 键 | HEAD 值 | 语义 |
|---|---|---|
| `engine` / `task` / `resource_class` | `xtb` / `conformer_search` / `cpu` | CPU 主引擎；HF-3c 在 job 内（`engine_actual="xtb+orca"`） |
| `method` / `basis` | `GFN2-xTB` / `""` | 精修/排序方法（GFNFF 不可替代，见 §7.7） |
| `solvent` / `solvent_model` | `""` / `ALPB` | 气相 |
| `energy_window_kcal` | 6.0 | 电子候选窗（GFN2 优化后的保留窗） |
| `retention_rule` | `free_energy_only` | 最终系综只留成功自由能帧（D3） |
| `deduplicate` | true | 重原子、对称性感知 RMSD <0.5 Å 贪心去重 |
| `parameters.stereo.*` | 见配置 | `post_opt_check: true`（无条件）、`min_accepted: 256`、`low_yield_ceiling: 512` |
| `parameters.relaxation.opt_level` | `normal` | GFN2 opt 收敛级别 |
| `parameters.relaxation.retry_cycles` | 500 | 单帧失败后用 `--cycles 500` 重试 1 次 |
| `parameters.relaxation.per_conformer_timeout_seconds` | 600 | 单帧超时 |
| `parameters.relaxation.max_failure_fraction` | 0.05 | 批失败阈值 |
| `parameters.retention.energy_window_kcal` | 6.0 | 同 job 级键（refine 优先读这里，`refine.py:467-473`） |
| `parameters.retention.rmsd_threshold_A` | 0.5 | 去重阈值 |
| `parameters.retention.max_retained` / `min_retained` | 1000 / 20 | 保留上限（对齐 F2 cap）/ 下限（不足即 failed） |
| `parameters.thermochemistry.enabled` | true | 关闭会直接 `thermochemistry_disabled`（HEAD，`refine.py:461-465`） |
| `parameters.thermochemistry.scope` | `top100` | 默认只对 GFN2 电子最低 100 帧做 HF-3c/mRRHO |
| `parameters.thermochemistry.hit_count_guard` | `min_hit:5, escalate_to:all` | top100 命中 <5 → 自动 escalated 到 all（`thermo_ensemble.py:266-290`） |
| `parameters.thermochemistry.max_pool` | 1000 | scope=all 时封顶 |
| `parameters.thermochemistry.electronic.*` | ORCA HF-3c，20×1 core | 单点 |
| `parameters.thermochemistry.mrrho.*` | xTB GFN2，bhess normal，sthr 50，imagthr −100，20×1 core | 热化学 |
| `parameters.thermochemistry.selection.*` | `E_HF3c_plus_G_RRHO`，`require_free_energy: true` | 排序公式与筛选 |

### 4.5 `v5.levels.L4.jobs.single_point`（`:1042-1052`）

| 键 | HEAD 值 | 语义 |
|---|---|---|
| `engine` / `task` / `resource_class` | `orca` / `sp` / `cpu` | L4 排序单点 |
| `method` / `basis` / `aux_basis` | `HF-3c` / `""` / `""` | HF-3c 复合方法，无 DFT grid |
| `grid` | `""` | 同上 |
| `solvent` / `solvent_model` | `""` / `CPCM` | 气相 |

> `single_point` 只跑 `best_conformer`（`minimum_single_point_dep="conformer_search"`，`profiles.py:117`；`conformer_scope="ranked_retained_conformers"` 是**死元数据**，见 §9.5）。

---

## 5. 代码资产表

> 行号基线 `HEAD e9a77ea`。表中的「测试覆盖」是现有 pytest 文件（CI 见 `.github/workflows/ci.yml:53-74`）。

### 5.1 核心代码

| 文件 | 职责 | 关键类/函数 | 测试覆盖 |
|---|---|---|---|
| `rph_core/utils/avgflow_interface.py`（657 行） | AvgFlow 子进程边界：preflight、seed、超时/退出码、manifest 校验、GPU 锁、job 复用 | `AvgFlowConfig.from_config`、`preflight`、`expected_symbols`、`job_seed`/`np_seed_from_job_seed`、`generate_raw_ensemble`、`_manifest_matches`、`AvgFlowError`（exit 10–14） | `test_v5_avgflow_adapter.py`、`test_v5_l4_two_jobs.py` |
| `scripts/v5/avgflow_generate.py`（636 行） | 唯一 import JAX/Flax 的 launcher；逐轮生成、立体 gate、检查点、四文件 | `_build_model`、`_load_generation_config`、`_read_round_frames`/`_write_round`、`_write_xyz`、`main`；`_BASE_CFG` | `py_compile`（CI）、`test_v5_avgflow_adapter.py`（通过 mock 调用） |
| `rph_core/v5/planning/conformer/generate.py`（79 行） | GPU job 编排：调 `qc_jobs.run_conformer_generate`，校验 raw/manifest，映射 `GenerationError` | `run_avgflow_generation`、`GenerationError` | `test_v5_l4_two_jobs.py::test_real_executor_generate_calls_qc_jobs_boundary` |
| `rph_core/utils/qc_jobs.py:399-443` | GPU 生成统一入口（`qc_jobs` 边界；不绕过） | `run_conformer_generate` → `generate_raw_ensemble` | 同左；`test_v5_avgflow_adapter.py::test_gpu_job_boundary_maps_success_and_failure` |
| `rph_core/utils/qc_jobs.py:446-552` | GFN2-xTB 批处理：逐帧独立目录、失败重试、失败率判定 | `run_xtb_ensemble` | `test_v5_l4_real_mocked.py::test_run_xtb_ensemble_uses_one_work_dir_per_frame_and_retries` |
| `rph_core/utils/qc_jobs.py:555-612` | CPU job 统一入口（无 CREST fallback） | `run_conformer_search` → `run_conformer_refinement` | `test_v5_l4_real_mocked.py::test_qc_jobs_boundary_returns_complete_payload` |
| `rph_core/v5/planning/conformer/refine.py`（1006 行） | CPU 六阶段流水线 + 证据 + 日志 | `run_conformer_refinement`、`_load_upstream_manifest`、`_run_relaxation`、`_hf3c_runner`、`_mrrho_runner`、`_yield_tier`、`_write_refine_log` | `test_v5_conformer_ensemble.py`、`test_v5_thermo_ensemble.py`、`test_v5_l4_real_mocked.py`、`test_v5_stereo_postopt.py` |
| `rph_core/utils/stereo_filter.py`（788 行） | 目标立体集合、逐帧判定、整体镜像救援（写镜像坐标）、post-opt 复检 | `extract_stereo_targets`、`evaluate_frame`、`filter_raw_frames`、`filter_post_opt_frames`、`write_xyz_frames_atomic`、`StereoPass` | `test_v5_stereo_filter.py`（12）、`test_v5_stereo_postopt.py`（4） |
| `rph_core/utils/conformer_ensemble.py` | 去重/能量窗/排序/多帧写出（纯函数） | `select_candidates`、`write_ensemble_frames`、`write_energy_table` | `test_v5_conformer_ensemble.py`（10） |
| `rph_core/utils/thermo_ensemble.py` | HF-3c + mRRHO 编排、G/布居、`thermo.json`、hit guard | `run_thermo_ensemble`、`write_thermo_artifacts`、`ThermoOptions` | `test_v5_thermo_ensemble.py`（11） |
| `rph_core/v5/planning/executor.py:1780-1860` | `conformer_generate` 分派与资产证据 | `RealExecutor._run_conformer_generate` | `test_v5_l4_two_jobs.py`、`test_v5_l4_real_mocked.py` |
| `rph_core/v5/planning/executor.py:1862-1986` | `conformer_search` 依赖解析、hash 校验、资产构建 | `_run_conformer_search` | 同上 + `test_v5_executor.py` |
| `rph_core/v5/planning/executor.py:457-536` | 复用资产时重新挂接 `accepted.xyz` 与 `raw.xyz`（不把 raw 当 species 几何） | `adopt_reused_asset` | `test_v5_l4_two_jobs.py` |
| `rph_core/v5/planning/profiles.py:99-118` | L4 三 obligation 计划与角色 | `_LEVEL_JOB_PLAN["L4"]`、`L4_CONFORMER_ROLES` | `test_v5_planning.py:138-141, 206` |
| `rph_core/v5/planning/profiles.py:399-431` | 把 `v5.avgflow` 路径/哈希并入 generation 参数（job 身份） | （profile 构造内联） | `test_v5_planning.py`、`test_v5_recompute_epoch.py` |
| `rph_core/v5/planning/obligations.py:573-600` | 按 job 顺序展开依赖链 | `_emit_species_chain` | `test_v5_l4_two_jobs.py`、`test_v5_planning.py` |
| `rph_core/v5/planning/runner.py:318-350, 513-520, 626-634` | `--class gpu/cpu` 过滤、`waiting_dependency`、resource_class 判定 | `run_pending` | `test_v5_l4_two_jobs.py`、`test_v5_l4_real_mocked.py` |
| `rph_core/v5/planning/cli.py:260-360` | `rph-c plan/run/resume` 参数（`--level/--graph/--out/--obligations/--class/--real/--resume/--recompute`） | `build_parser` | 手动/CI collect |
| `rph_core/v5/planning/assets.py:472-489` | dry-run 的 `conformer_generate` 证据（`not_executed`，无能量） | `_evidence_payload` | `test_v5_planning.py` 等 |
| `rph_core/v5/planning/assets.py:624-700` | `qc_asset.v1` 组装（files/evidence/engine_version） | `build_asset` | `test_v5_l4_two_jobs.py::test_generation_asset_has_no_energy_and_honest_engine_version` |
| `bin/rph-c` | V5 Agent C CLI 入口（thin wrapper） | `main` | — |

### 5.2 测试与 CI

| 测试文件 | 覆盖点 | 用例数 |
|---|---|---|
| `tests/test_v5_avgflow_adapter.py` | launcher 请求构造、完整复用（不碰 GPU）、raw hash 失配重生成、exit code 映射、符号表失配、incomplete、N 立体中心 preflight、generation config 变更复用失效、target 模式、低产率 exit 14 | 12 |
| `tests/test_v5_l4_two_jobs.py` | `expected_symbols`、preflight 失败、GPU 错误映射、无 raw 的 CPU 失败、GPU 资产无能量且 engine_version 诚实、executor 边界调用、缺依赖不回落 RDKit、failed search → SP waiting、missing upstream、新式 GPU 资产缺 accepted 时报错 | 13 |
| `tests/test_v5_l4_real_mocked.py` | `qc_jobs` 边界 payload、executor 构建可读 CPU 资产、RefinementError 映射、逐帧 work_dir + 重试 | 4 |
| `tests/test_v5_stereo_filter.py` | 目标提取、镜像、局部反转、E/Z、伪中心、排除 N | 12 |
| `tests/test_v5_stereo_postopt.py` | post-opt 复检；prefiltered GPU accepted 跳过 raw gate；镜像坐标落盘 | 4 |
| `tests/test_v5_conformer_ensemble.py` | 6 kcal、对称 RMSD 去重、排序、XYZ/energies、cap | 10 |
| `tests/test_v5_thermo_ensemble.py` | top100/all、G、布居、虚频、defer、JSON、hit guard | 11 |
| `tests/test_v5_planning.py` | L4 配置断言（engine/resource_class/target/max_raw）、obligation 计数、`expected_evidence`、job_key | 54 |
| `tests/test_v5_recompute_epoch.py` | `--recompute generate` 只 bump generate key、CPU key 随动、supersede | 8 |

CI：`.github/workflows/ci.yml:51-52` `py_compile scripts/v5/avgflow_generate.py`；`:54-75` 跑上述 V5 测试（全部 mock/合成，无 GPU/ORCA/xTB 依赖）。本地 collect 实测：`pytest --collect-only tests/test_v5_avgflow_adapter.py tests/test_v5_l4_two_jobs.py tests/test_v5_l4_real_mocked.py tests/test_v5_stereo_filter.py tests/test_v5_stereo_postopt.py tests/test_v5_conformer_ensemble.py tests/test_v5_thermo_ensemble.py` → **69 tests collected**（2026-12-08 实测）。

---

## 6. 数据契约（四文件 + manifest 完整字段）

### 6.1 目录布局（实测）

```text
<out>/work/jobs/<gpu_obligation_id>/          # Job A: conformer_generate
├── round_0000/{raw.xyz, manifest.json}       # 每轮检查点（avgflow_round.v1）
├── round_0001/ ...                            # 最多 8 轮（16384/2048）
├── raw.xyz                                   # 全部已生成帧（<= max_raw_conformers）
├── accepted.xyz                              # 仅通过目标 stereo 的帧；镜像坐标已落盘
├── stereo.jsonl                              # GPU raw gate 逐帧判决
├── generation_manifest.json                  # 完成提交点（avgflow_generation.v1）
├── decision.json                             # 自适应轮次摘要
├── avgflow.log                               # launcher stdout+stderr
└── .avgflow_gpu.lock                          # 文件锁（若不在 work/jobs 布局下则落在 run 根）
<out>/work/jobs/<cpu_obligation_id>/          # Job B: conformer_search
├── accepted.xyz                              # 从上游复制（prefiltered=True）
├── stereo.jsonl                              # raw + post_opt 判决
├── opt/conf_XXXX/{in.xyz, xtbopt.xyz, ...}
├── energies.jsonl                           # conf_id/status/energy/attempts/error
├── basins.json                               # 去重盆地（l4_basins.v1）
├── candidates.xyz / candidates.energies      # 6 kcal 电子候选（内部，F2 不读）
├── thermo/<conf_id>/{in.xyz, hf3c 输出, xtb_enso.json, ...}
├── thermo.json                               # l4_thermo.v1
├── conformers.xyz / conformers.energies      # 最终自由能系综（F2 读）
├── best_conformer.xyz                        # G-min
└── refine.log
```

### 6.2 `raw.xyz`

- 多帧 XYZ；原子数行 = `natoms`，第二行注释 = launcher 写的 `avgflow seed=<job_seed> round=<r> frame=<global> batch=<batch>`（`avgflow_generate.py:465-472`）。
- 原子序 = `Chem.AddHs(Chem.MolFromSmiles(mapped_smiles))`；重原子按 SMILES 解析序，H 追加在尾部（`avgflow_interface.py:104-121`；设计 §4.5 有键长反证）。
- 帧数必须 = manifest `n_frames`；interface 会逐帧计数（`_count_xyz_frames`，`:230-254`）。
- **没有能量**；`candidates.xyz` 类的能量语义不属于 raw。

### 6.3 `accepted.xyz`

- 仅目标 stereo 帧；**镜像救援帧写的是 x→−x 后的坐标**，不是「原坐标 + 标记」（`stereo_filter.py:183-186, 681-745`；设计 §2.4 第 3 条）。
- 帧注释：`raw_frame=<i> mirrored=<0|1> stereo_ok=1`（`stereo_filter.py:711-715`）。
- 帧数必须 = manifest `n_accepted`；interface 会校验（`avgflow_interface.py:622-628`），且 reused 时也校验（`:440-447`）。
- CPU 侧 `refine.py` 会把它重新包装成 `StereoPass(stage="raw_gpu", n_checked=manifest.n_seeds_raw, n_mirrored=manifest.n_mirrored_rescued)`，从而**不再重跑 raw gate**（`refine.py:522-571`）。

### 6.4 `stereo.jsonl`

每行一个 JSON 对象；实测 `adaptive_smoke` 的字段（`stereo_filter.py:469-509`）：

| 字段 | 类型 | 语义 |
|---|---|---|
| `frame_index` | int | 原始帧序号 |
| `ok` | bool | 是否通过目标 stereo |
| `verdict` | str | `ok` / `mirrored` / 失败原因（`StereoFrame.verdict`） |
| `mirrored` | bool | 是否通过整体镜像救援 |
| `n_centres` | int | 该帧判定的中心数 |
| `n_inverted` | int | 反向手性中心数 |
| `ez_ok` | bool | E/Z 是否全部匹配 |
| `reason` | str\|null | 失败原因码 |
| `expected` / `labels` | dict | 目标/实测 CIP 标签（真实含立体中心时非空） |
| `coord_sha256` | str | 该帧坐标 SHA-256（`sha256:` + hex） |
| `stage` | str | `raw` 或 `post_opt` |
| `conf_id` | str（post_opt 才有） | 优化构象 id（`StereoFrame.record`，`:491-509`） |

### 6.5 `generation_manifest.json`（完整字段表）

`avgflow_generation.v1`，由 launcher 最后原子写（`avgflow_generate.py:554-598`）。实测样本：`.v5_local/real_task_test/row_036_adaptive/runs/L4/work/jobs/ob_315ae64ac9f0/generation_manifest.json`。

| 字段 | 类型 | 语义 / 实测值 |
|---|---|---|
| `schema_version` | str | `avgflow_generation.v1` |
| `model` | str | `avgflow_64m` |
| `checkpoint` | str | checkpoint 绝对路径 |
| `checkpoint_sha256` | str | `sha256:` + hex（与 §3.2 一致） |
| `generation_config` | str\|null | yaml 绝对路径 |
| `generation_config_sha256` | str\|null | `sha256:` + hex |
| `smiles` | str | **mapped_smiles**（isomeric，含 map number） |
| `symbols` | list[str] | `AddHs(mapped)` 符号表（逐位用于原子序校验） |
| `natoms` | int | 原子数 |
| `n_seeds` / `max_raw_conformers` | int | 均为 raw 上限（HEAD 16384） |
| `target_accepted` | int | 256 |
| `n_frames` | int | 实际生成帧数（<= 上限；实测 10240） |
| `n_accepted` | int | 立体合法帧数（实测 285） |
| `n_mirrored_rescued` | int | 镜像救援成功帧数（实测 142） |
| `stereo_filtered` | bool | true |
| `stereo` | dict | `n_checked/n_accepted/n_mirrored_rescued/n_rejected/pass_rate/stage="raw"/n_centres/target_centres/target_ez_bonds` |
| `n_steps` / `solver` / `t_schedule` | int/str | 采样参数 |
| `batch_size` | int | 实际使用的 batch（降级后的值） |
| `device` | str | `gpu` |
| `jax_version` | str | `0.5.0` |
| `job_seed` / `np_seed` | int | 种子（见 §3.4） |
| `rounds` | list[dict] | 每轮 `avgflow_round.v1`：`round/seed/np_seed/n_raw/batch/wall_s/symbols/natoms/raw_sha256/complete` |
| `wall_s` | float | launcher 全程墙钟（实测 2592.1） |
| `raw_sha256` | str | `sha256:` + hex |
| `accepted_sha256` | str | `sha256:` + hex |
| `complete` | bool | `target<=0 or n_accepted>=target`；interface 另要求 `n_accepted>=target` 才不报 14 |

注意：
- 该 manifest **不含能量**、不含 `conformer_ensemble`，也没有 `generation_epoch`；F2 不读它。
- dry-run 的 GPU 资产不是这份 manifest，而是 `qc_asset.v1` 里的 `evidence.not_executed=true`（见 §6.8/§9.1）。
- 切换后 CREST 生成也写同名文件，但 schema 为 `l4_generation_manifest.v1`（见 §8.4）。

### 6.6 `decision.json`（自适应轮次摘要，`avgflow_generate.py:599-624`）

| 字段 | 语义 |
|---|---|
| `schema_version` | `avgflow_decision.v1` |
| `requested_frames` | raw 上限 |
| `target_accepted` | 目标 |
| `n_raw` / `n_accepted` | 实际帧数 / 合法帧数 |
| `round_sizes` | 按 `max_raw/round_size` 切出的计划轮次数组 |
| `rounds_reused` / `rounds_generated` | 复用轮数 / 本次生成轮数 |
| `batch_size` | 实际 batch |
| `stopped_reason` | `target_accepted` / `max_raw_cap` / `fixed_budget` |
| `complete` / `wall_s` | 是否达标 / 墙钟 |

### 6.7 哈希与校验规则

| 校验点 | 规则 | 实现 |
|---|---|---|
| checkpoint 身份 | `checkpoint_sha256` 进 manifest 与 job_key；不符则不复用 | `avgflow_interface.py:345-347`；`profiles.py:421-425` |
| generation config 身份 | 若路径存在则算 sha256 进 job_key 与 manifest；路径不变但内容变 → 旧资产不复用 | `avgflow_interface.py:348-352, 412-416`；`profiles.py:426-430` |
| 原子序 | `manifest.symbols == expected_symbols(mapped_smiles)` 逐位相等，否则 `atom_order_mismatch` | `avgflow_interface.py:581-587, 104-121` |
| raw 完整性 | 文件 sha256 == `raw_sha256`（去 `sha256:` 前缀比较）；帧数 == `n_frames` | `avgflow_interface.py:436-438, 595-601` |
| accepted 完整性 | 文件 sha256 == `accepted_sha256`；帧数 == `n_accepted` | `avgflow_interface.py:440-447, 622-628` |
| 完成判据 | `complete=true` 且 `n_frames∈(0,max_raw]` 且 `n_accepted>=target_accepted` 且 `n_accepted<=n_frames` | `avgflow_interface.py:317-353, 588-621` |
| CPU 侧 | `prefiltered=True` 时只校验 `accepted_sha256`；hash 不符 → `raw_hash_mismatch`（消息里保留「GPU seed bank 被替换」语义） | `refine.py:174-183`；`executor.py:1920-1929` |
| 下游消费 | F2 只读 `conformer_search`；`candidates.xyz` 不出现在 `conformer_source` | `refine.py:859-911`；设计 §4.4 |

哈希约定差异（易踩）：
- launcher/avgflow_interface 的 manifest 里是 **`sha256:<hex>` 前缀**；`contracts.sha256_file()` 返回 **纯 hex**（`contracts.py:358-366`），`qc_asset.v1` 的 `files[].sha256` 是纯 hex。
- 比较时必须 `split(":",1)[-1]`；文档/脚本混用时先对齐（`avgflow_interface.py:346-352` 就是这么写的）。

### 6.8 `qc_asset.v1` 映射（GPU 资产）

`build_real_asset`（`executor.py:2435-2456`）把 GPU 产物写成：

| `files[].kind` | 源文件 | `role` | sha256 |
|---|---|---|---|
| `raw_xyz` | `raw.xyz` | `raw` | `contracts.sha256_file`（纯 hex） |
| `accepted_xyz` | `accepted.xyz` | `accepted` | 同上 |
| `stereo_jsonl` | `stereo.jsonl` | `stereo` | 同上 |
| `generation_manifest` | `generation_manifest.json` | `manifest` | 同上 |
| `log` | `avgflow.log` | `log` | 同上 |

`evidence` 关键键（实测 `row_036_adaptive` 两个 GPU 资产）：`engine_actual="avgflow 64M"`、`generator.model/checkpoint_sha256/n_seeds_raw/n_accepted/target_accepted/stereo_filtered/n_mirrored_rescued/rounds/preflight`、`n_frames/n_accepted/target_accepted/reused/raw_sha256/accepted_sha256`、`energy=null`、`synthetic=false`。资产 `engine="avgflow"`、`engine_version="64M (ICML 2025)"`（`executor.py:2526-2533` 优先读 obligation 的 engine_version）。

`EXPECTED_ARTIFACTS["conformer_generate"]` 定义了 5 个 kind（含 `log`），见 `profiles.py:55-69`。

### 6.9 F2 消费契约（CPU 资产）

- `conformer_ensemble`：`geometry_file` / `energy_file` 为 run 相对路径（`_relative_to_run_root`，`refine.py:142-151`），`energy_method="HF-3c + GFN2-xTB mRRHO"`、`energy_basis="hf3c_plus_mrrho"`、`n_conformers`=成功 G 帧数、`retention_rule="free_energy_only"`、`energy_window_kcal=6.0`、`thermo_scope_actual`、`n_hit`、`atom_order="identity"`。
- `conformers.xyz`：只含有完整自由能的帧，按 `G=E_HF3c+G_RRHO` 升序；注释第一个 token = `G_total` hartree；`n_conformers` 必须等于文件帧数。
- `conformers.energies`：`idx  rel_G_kcal`；F2 只做「首帧是否最低」交叉校验。
- F2 的 1000 帧硬上限只读前 1000 帧；本口径默认 top100（escalated 时 ≤1000），与 cap 对齐（设计 §1.3）。

---

## 7. 实测资产 inventory

> 以下目录均在 `.v5_local/`（gitignored）。「生成时间」取文件 mtime / manifest；wall_s 取 manifest 或 refine.log。

### 7.1 本机 GPU/CPU smoke（2026-12-08 上午）

| 目录 | species / natoms | n_frames | n_accepted | target | device | wall_s | 生成时间 | raw_sha256（前 16） | 备注 |
|---|---|---|---:|---:|---:|---|---:|---|---|
| `.v5_local/adaptive_smoke` | `CCO`（乙醇），9 | 8 | 8 | 4 | gpu | 31.2 | 2026-12-08 09:57 | `92f534a31e19496b` | 1 轮 8 帧即达标；batch 8；n_steps 100；`stereo.jsonl` 8 行；accepted = 8 |
| `.v5_local/adaptive_smoke_chiral` | `C[C@H](O)[C@@H](F)C`，15 | 16 | 9 | 8 | gpu | 32.8 | 2026-12-08 09:58 | `5e8a854339ac6b0` | 2 轮；mirrored=3；pass_rate 0.5625；target_centres [1,3] |
| `.v5_local/adaptive_cpu_smoke` | 同上（输入 = chiral 的 accepted.xyz，sha `b367dc…` 与之一致） | 9 输入 | 9 | — | cpu（精修） | 4.1 | 2026-12-08 10:05 | — | GFN2 opt 9/9；3 basins；3 candidates；thermo 3/3 `complete`；`best_thermo=conf_0006`；无生成 manifest（纯 CPU job 目录） |

补充件哈希（sha256）：

| 文件 | sha256 |
|---|---|
| `adaptive_smoke/generation_manifest.json` | `089b267ce7d07706743064c3aa9f88ed9a0a285300c4aa560a8116589e14700d` |
| `adaptive_smoke/decision.json` | `7dbb4141dd9f0e3102e288886d6a801a9e2c42d5f56e03861eb182ec82e3daeb` |
| `adaptive_smoke/stereo.jsonl` | `34f8596077c0df6085205c6b866cf5f5ed70c280fadba726977f1de1ca7de639` |
| `adaptive_smoke/raw.xyz` | `92f534a31e19496b5e34bcd00ae2f789ffc61be9564903d7bee03674ed7d9021` |
| `adaptive_smoke/accepted.xyz` | `87e1460d1d3bbf1d9190604a252bb18c773b38c67ea9b7f177acef500bb99721` |
| `adaptive_smoke_chiral/generation_manifest.json` | `e19e92d21c3e8868012065a42cb5c32fb05e1cc3bacc7331f1a0d48666516fa4` |
| `adaptive_smoke_chiral/raw.xyz` | `5e8a854339ac6b09ac499ae7b3d152632e6dc090ccd87666cce72c815eeb5526` |
| `adaptive_smoke_chiral/accepted.xyz` | `b367dcdd93815b257d9899dfb4a6bec31a52f8632db8f81032743d0d286f22ef` |
| `adaptive_cpu_smoke/refine.log` | `2e71a5d36edba112d967e7a4700acaeb8c5973b8775c4125140171970dfd727a` |
| `adaptive_cpu_smoke/thermo.json` | `31a89b79f4b6f78912d033a9a5ebac650cef8d6955b9715ee1ab828e02512257` |
| `adaptive_cpu_smoke/conformers.xyz` | `d3996fb5fa265f92a23934d5bc1bbbdd25fe384d4068fd47d981604598e8c8ec` |

> ⚠️ **产物与 HEAD 代码的口径差异（未验证）**：两个 adaptive smoke 的 `decision.json.rounds_generated` 分别是 **2 / 4**，但 manifest 的 `rounds` 只有 **1 / 2** 项，实际 `n_frames` 也只有 8/16。HEAD 的 launcher 写的是 `len(generated_rounds)`（`avgflow_generate.py:610`），按代码应为 1/2。产物 mtime（09:57–09:58）早于 `b577110`（12:15），因此判定为**旧版 working-tree launcher 生成的历史产物**；以 manifest 的 `rounds` 数组与 `n_frames` 为准。

### 7.2 真实 LSF run：`row_036_adaptive`（2026-12-08，current 口径）

来源：`.v5_local/real_task_test/row_036_adaptive/runs/L4/`（`run_id=v5-20261208T020808Z-a45394`，`executor=real`，resources 10 cores / 25 GB / lease 32400；`run_manifest.v1.json` counts：6 obligations / done 4 / skipped 2 / failed 0）。GPU 10:08–11:10（设计 §0.5.6）；CPU 11:10–11:30。

| job / species | n_frames | n_accepted | target | device | wall_s | 完成时间 | raw_sha256（前 16） | accepted_sha256（前 16） | 备注 |
|---|---:|---:|---:|---|---:|---|---|---|---|
| GPU `sp_row_036_1`（41 原子，3 中心） | 4096 | **435** | 256 | gpu | 1139.2 | 10:27:12 | `efd3577ab4831192` | `dab805bf8887d285` | 2 轮；mirrored=210；pass_rate 0.1062；batch 64；jax 0.5.0 |
| GPU `sp_row_036_product`（54 原子，5 中心） | 10240 | **285** | 256 | gpu | 2592.1 | 11:10:30 | `6a2562305b772793` | `7b06fc6800696d2a` | 5 轮；mirrored=142；pass_rate 0.02783；低产率物种靠自适应补到 256+ |
| CPU `sp_row_036_1` search | 435→435 opt | — | min 256 | cpu | 365.0 | 11:30 前 | — | — | 113 basins、101 candidates（6 kcal，`truncated=true`）、thermo 101/101 `all_escalated`（`n_hit=0`）、`best=conf_0118`、`yield_tier=low_yield`；SP 4.4 s |
| CPU `sp_row_036_product` search | 285→285 opt | — | min 256 | cpu | 837.9 | 11:30 前 | — | — | post-opt 1 rejected、pass_rate 0.99649；156 basins、130 candidates、thermo 130/130 `all_escalated`；`best=conf_0261`；SP 6.2 s |

资产层：
- `qc_asset.v1.json`：63,352 B，sha256 `5532d305730ea191abf96e247534357f36a5fca698e0821bc47dbb2eea97d0bf`；6 个资产全部 `validate_qc_asset` 通过（设计 §0.5.6）。
- `conformers.xyz` 帧数 = `n_conformers` = energies 行数（101 / 130）；`best_conformer` 等于 G-min 帧（设计 §0.5.6）。
- 磁盘：整个 L4 run **823 MB**；GPU product job 48 MB（raw.xyz 22,127,770 B、accepted.xyz 796,547 B）、active GPU job 16 MB（raw 6,773,674 B）、CPU active job 284 MB（逐帧 opt 日志为主；product 的 CPU 目录未单独计量，整 run 823 MB 已含）。

### 7.3 对照：`row_036_avgflow`（2026-12-08 00:40，旧固定 4096 口径）——自适应改版的直接动因

来源：`.v5_local/real_task_test/row_036_avgflow/runs/L4/`（`run_id=v5-20261208T004057Z-c7ca8d`；`counts`：6 obligations / done 2 / failed 1 / skipped 2 / waiting_dependency 1 → `status=partial_failure`）。

| job / species | 事实 | 证据 |
|---|---|---|
| GPU generate `sp_row_036_1` | 4096 raw，wall **749.4 s**，2 轮 | `work/jobs/ob_7796c6b14f49/generation_manifest.json` |
| GPU generate `sp_row_036_product` | 4096 raw，wall **977.0 s**，2 轮 | `work/jobs/ob_9db51ea551e9/generation_manifest.json` |
| CPU search `sp_row_036_1` | 4096 raw → CPU 侧 390 stereo accepted（`min_accepted=128`）→ 89 G 帧（`n_conformers=89`、`n_unique_basins=96`、`truncated=true`）、`yield_tier=low_yield`、wall 299.1 s | `qc_asset.v1.json` 中 `qc_0506a8c16e37` |
| CPU search `sp_row_036_product` | **failed**：`only 89 raw frames passed the stereo gate (< 128)`，6 attempts | `run_manifest.v1.json` 中 `qc_d6247532ab3a` 的 `error` |
| 结论 | 固定 4096 raw 对 5 中心产物不够；自适应 10240 raw 后 285 accepted 进入 CPU | 设计 §0.5.6「真实 LSF 验证」；两个 run 目录对比 |
| `qc_asset.v1.json` | 8 个资产（含 3 个 failed search）；hash `d601fef6…` | 实测 |

> 注：`row_036_avgflow` 的 GPU 资产只有 `raw_xyz + generation_manifest + log` 三类文件（无 accepted/stereo），因为旧口径的 raw stereo gate 在 CPU；这是与 current 口径的**结构性差异**，不是数据损坏（`qc_asset` 中 `evidence.generator.n_accepted` 为 null）。

### 7.4 预检失败样本：`row_013_avgflow`

`.v5_local/real_task_test/row_013_avgflow/runs/L4/qc_asset.v1.json` 里 4 个 `conformer_generate` 全为 `failed`，错误均为：

```text
ExecutionError: avgflow_12:stereo_unspecified_stereocentre:
unspecified_stereocentre: atom 8 (C) is a potential chiral centre without a specified configuration
```

说明：`require_explicit=true` 的立体化学 preflight 在 GPU 之前就把「未指定手性」的物种挡下，`files=[]`、不烧 GPU（证 `avgflow_interface.py:151-170`）。

### 7.5 早期固定预算 smoke（历史，仅证明链路跑通）

| 目录 | 内容 | 实测字段 |
|---|---|---|
| `.v5_local/exec_smoke/two_job_gpu_real/gpu` | 15 原子物种、16 帧、`n_steps=100`、device gpu、batch 16 | wall 26.5 s；raw sha `cf30beef…`；manifest 无 target/accepted 字段 |
| `.v5_local/exec_smoke/two_job_real/gpu` | 同物种、4 帧、`n_steps=20`、**device cpu**、batch 4 | wall 38.6 s；raw sha `70f9b611…`（链路冒烟，不是生产性能数据） |
| `.v5_local/exec_smoke/gpu_cpu_probe` | 1 帧、`n_steps=1`、round 复用（`rounds_reused=1`） | wall 3.5 s（round wall 33.6 s 为首次编译，时延不可比） |
| `.v5_local/exec_smoke/cpu_real_run/generation_manifest.json` | 4 帧、无 checkpoint/engine 字段 | 早期占位/中间态产物，不入生产统计 |

这些目录**早于** b577110 的自适应契约，字段不完整；只用于「subprocess → 四文件 → CPU 消费」的端到端链路证据。

### 7.6 基准报告关键测量（来源：`.ds_scratch/AVGFLOW_BENCHMARK_REPORT.md`）

| 指标 | 数值 | 来源行 |
|---|---|---|
| 物种/规模 | 13 个真实反应物种，41–68 原子（含 Si 保护基） | 报告 `:12-13` |
| 每物种生成量 | 8192（合计 106,496） | `:12` |
| 采样设置 | Euler 100 步、uniform、batch 64、128 轮×64 | `:31-35` |
| 覆盖率（COV-R，≤1 kcal 盆地、重原子对称 RMSD<0.5 Å） | 32: 12.7%（0/13）；64: 21.0%；128: 37.2%（2/13）；256: 43.0%（2/13）；512: 57.5%（3/13）；1024: 75.2%（4/13）；2048: 87.8%（8/13）；4096: 94.2%（10/13）；8192: 97.9%（11/13） | `:80-90`；`:62-76` 明细 |
| 最低能构象首现 | 中位第 343、均值 1108、最晚 7872；4096 内 12/13，8192 内 13/13 | `:92-93` |
| 最软物种 | `052_1` 40 盆地：8192 只到 78%、首现 #7872；`051_1` 22 盆地 8192 → 95% | `:64-65, 106, 115-118` |
| 局部几何 | C–Si 1.901 vs 1.909 Å；C–H 1.086 vs 1.087 Å；O–Si 1.617 vs 1.638 Å | `:122-129` |
| 速度（报告 §1/§7） | 13 物种总 293.9 min（4.9 h）vs CREST 55.1 h，加速 **11.2×**；100 步约 **3.4–4.0 构象/s**（68 原子） | `:17-22, 148` |
| 每分子时间（报告 §6） | 8192 帧 21–23 min | `:137-139` |
| 环境 | Python 3.11、jax 0.5.0、cuDNN 9.29、rdkit 2024.03.5；权重 4 个共 3.1 GB | `:177-179` |

> **报告内部/报告与设计文档的冲突**（详见 §10.1）：报告 `:17-22` 的 4.9 h/11.2× 与设计 §2.4 的重算（7.2 h vs 55.1 h ≈7.6×，有效产率打折后 ~3.8×；「4.9 h 是 9 物种」）不一致；报告 `:137-139` 的「8192=21–23 min」也与本机 `row_036` 实测吞吐（约 3.9–4.1 帧/s，8192 需 ~33–35 min）不一致。归档以「单 run manifest 实测」为主，报告数字作历史参考。

### 7.7 本机补充实测（决定「必须精修」）

来源：`docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` §2.3/§2.3.1/附录 A（`.ds_scratch/avgflow_wf_probe/` 原始 JSON 为底数）。

| 实验 | 结果 | 来源 |
|---|---|---|
| GFN2 SP vs GFN2 opt 能级秩相关（`row_034_1`，200 构象） | **Spearman 0.566 ≈ 0.57** | 设计 §2.3、附录 A |
| SP≤min+3 kcal 预筛 | 真低能（opt≤3 kcal）98 个只召回 41（42%） | 同上 |
| GFN2 opt 耗时（200 帧 40 并发） | 中位 **18.25 s**、p90 33 s（9.15 s 是 4 帧顺序跑，不作为空载中位） | 附录 A |
| GFN2 SP 耗时 | 0.35 s/构象（1 线程） | 附录 A |
| GFNFF opt + GFN2 SP | 1.27 s/构象；Spearman 0.680；相对能偏差均值 1.11 kcal、仅 32% ≤0.5 kcal → **不能排序** | 设计 §2.3.1 |
| GFNFF 预优化 + GFN2 opt | 13.8 s vs 直接 18.1 s；**44% 构象换盆地（RMSD>0.5 Å）** → 不能替代 | 设计 §2.3.1 |
| 原始构象近邻重原子 RMSD | 最小 0.62 Å、中位 1.86 Å → 无近重复可省 opt | 附录 A |
| GFN2 收敛 | 1000 帧首轮 998 成功；2 帧 219 步不收敛，`--cycles 500` 后收敛 | 附录 A |
| 并发扩展 | 20 workers 25.6 s vs 40 workers 28.5 s（0.90×）→ **20 路是拐点** | 附录 A |
| 立体化学产率 | `034_1`/`003_1`/`052_1` 各 256 帧：全对 126/123/99，整体镜像 130/133/104，局部反转 0/0/53 → 有效产率 100%/100%/79%；E/Z 约 50–64% 正确 | 附录 A；ADAPTER_MEMO |
| 3 中心 + E/Z | `039_1` 400 帧：全对 52 / 全反转 62 / 局部反转 286 → 镜像救援后手性产率 **28.5%**，叠加 E/Z 约 19% | 附录 A |

---

## 8. 如何切回 AvgFlow（最小配置 diff + 命令 + 验证）

> 目标：在「CREST GFN-FF 默认」的工作树上，恢复成「AvgFlow 64M GPU 生成 + CPU 精修」。
> 两个层次：(A) 只切生成器（保留当前电子能口径）；(B) 完整恢复归档口径（AvgFlow + GFN2 normal + HF-3c/mRRHO 自由能 + HF-3c SP）。默认推荐 (B)，因为本档案冻结的是整条链。

### 8.1 最小 config diff（`config/defaults.yaml`）

**(A) 只把生成器切回 AvgFlow**（CPU 侧保持 `electronic_energy_only` / tight / r2SCAN-3c）：

```yaml
v5:
  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1   # 建议：与生成器口径一致；会改 job_key
      jobs:
        conformer_generate:
          engine: avgflow            # was: crest
          resource_class: gpu        # was: cpu
          method: ''                 # 删除 GFN-FF；保留也无害，但会进 job_options
          parameters:
            model: avgflow_64m
            target_accepted: 256
            max_raw_conformers: 16384
            round_raw_size: 2048
            stereo:
              require_explicit: true
              rescue_global_mirror: true
              exclude_nitrogen_centres: true
```

**(B) 完整恢复归档口径** = (A) + 以下覆盖：

```yaml
v5:
  planning:
    conformer:
      retention_rule: free_energy_only      # was: electronic_energy_only
  levels:
    L4:
      profile_id: v5_L4_avgflow64m_gfn2_hf3c_v1
      jobs:
        conformer_search:
          retention_rule: free_energy_only
          parameters:
            relaxation:
              opt_level: normal             # was: tight
            thermochemistry:
              enabled: true                 # was: false（块本身保留，直接打开）
        single_point:
          method: HF-3c                     # was: r2SCAN-3c
          grid: ''                          # HF-3c 无 DFT grid
```

并确认：

```yaml
v5:
  avgflow:
    enabled: true                          # HEAD 默认 false；必须本机覆盖
    repo: /home/xieningke/RPH/.ds_scratch/avgflow
    python: /home/xieningke/RPH/.ds_scratch/envs/avgflow/bin/python
    checkpoint: /home/xieningke/RPH/.ds_scratch/avgflow/checkpoints/avgflow_64m.pkl
    generation_config: /home/xieningke/RPH/.ds_scratch/avgflow/config/generation_config/avgflow_64m_gen.yaml
  engine_versions:
    avgflow: "64M (ICML 2025)"             # 已存在，不用改
```

说明：
- 同时可删除 CREST 专属键（`energy_window_kcal`/`search_method`/`ewin_kcal`/`preselect_window_kcal`/`search_mode`/`additional_flags`/`seed`/`max_atoms_exclusive`）：留着不会改变 avgflow 分支读取（`avgflow_interface.py:374-389` 只读 `parameters.target_accepted/max_raw_conformers/round_raw_size/stereo`），但会改变 job_key。
- 不要直接改 committed `config/defaults.yaml` 做本机运行：真实 run 的做法是复制成 `<run>/run_config.yaml` 后改（证据：`.v5_local/real_task_test/row_036_adaptive/run_config.yaml:596-616`；`rph-c ... --config`）。本档的 diff 只说明「哪些键要改」。
- `profiles.expected_evidence["conformer_search"]["retention_rule"]` 在 `HEAD e9a77ea` 是写死的 `free_energy_only`（`profiles.py:280-284`）；本会话工作树已改为**从 `conformer_search.retention_rule` 配置推导**（`expected_evidence(..., conformer_retention_rule=...)`），因此切回 (B) 是纯配置改动，不需要再同步改代码。
- `profile_id` 进 job_key；切回会让 L4 全部 job_key 变化 → 旧资产不复用（预期）。若要复用旧 run，用同一 `--out` + `--resume` 前先接受 key 变化会导致重算；或 `--recompute generate`。

### 8.2 命令序列（双节点；开发机可用 `--class all` 串行）

```bash
# 0) 准备 obligations：plan 目录与 run 目录分开；两台节点必须共享同一个 run --out
#    （实测布局：<run>/plan_L4/obligations.json + <run>/runs/L4/...）
bin/rph-c plan --graph <run>/graph/reaction_graph.v1.json --level L4 \
  --out <run>/plan_L4 --config <run_config.yaml>

# 1) GPU 节点：只跑 conformer_generate；绝不起 xTB/ORCA
bin/rph-c run --graph <run>/graph/reaction_graph.v1.json \
  --obligations <run>/plan_L4/obligations.json \
  --out <run>/runs/L4 --class gpu --real --resume --config <run_config.yaml>

# 2) 确认 GPU job 全部 done（accepted.xyz + generation_manifest.json 齐全）后，CPU 节点：
bin/rph-c run --graph <run>/graph/reaction_graph.v1.json \
  --obligations <run>/plan_L4/obligations.json \
  --out <run>/runs/L4 --class cpu --real --resume --config <run_config.yaml>

# 3) 重算（只重生成 / 只重精修 / 只重热化学）
bin/rph-c plan --graph <graph> --level L4 --out <run>/plan_L4 --recompute generate --config <run_config.yaml>
bin/rph-c run  --graph <graph> --obligations <run>/plan_L4/obligations.json --out <run>/runs/L4 --class gpu --real

# 开发机串行（仅调试；同一 run --out 只允许一个 run_pending）
bin/rph-c run --graph <graph> --obligations <obligations.json> --out <run>/runs/L4 --class all --real --resume
```

要点：
- `run` 默认 dry-run；必须 `--real` 才走 `qc_jobs`/`RealExecutor`（`cli.py:265-279`）。
- `--class gpu|cpu|all` 只过滤执行，不改变义务（`runner.py:513-520`）；另一类保持 pending。
- GPU 任务先写完、CPU 后跑（D7 串行硬规则）；CPU 缺上游时 `waiting_dependency`，不失败、不占 lease。
- 若只想调试生成段而不跑 CPU，可在 CPU 侧用 `--dry-run` 验证 obligations 结构，但不要用 dry-run 资产做科学结论（见 §9.1）。

### 8.3 验证命令（切回后至少跑这些）

```bash
# 语法/导入
python -m py_compile scripts/v5/avgflow_generate.py rph_core/utils/avgflow_interface.py \
  rph_core/v5/planning/conformer/generate.py rph_core/v5/planning/conformer/refine.py
python scripts/ci/check_imports.py rph_core

# 归档相关的单元/契约测试（CI 同款，全 mock）
pytest -q tests/test_v5_avgflow_adapter.py tests/test_v5_l4_two_jobs.py \
  tests/test_v5_l4_real_mocked.py tests/test_v5_stereo_filter.py \
  tests/test_v5_stereo_postopt.py tests/test_v5_conformer_ensemble.py \
  tests/test_v5_thermo_ensemble.py tests/test_v5_planning.py

# 配置解析/Dry-run 义务（不跑 QC）
bin/rph-c plan --graph <graph> --level L4 --out /tmp/l4_plan_check --config <run_config.yaml>
python - <<'PY'
import json
ob=json.load(open('/tmp/l4_plan_check/obligations.json'))
for o in ob['obligations']:
    if o['level']=='L4':
        print(o['job_type'], o['resource_class'], o['job_key'][:12])
PY

# 真实 GPU 小样本（可选）：1 物种、target 4、2 轮，确认四文件
# 用 run_config 把 target_accepted 临时调小；跑完检查：
python - <<'PY'
import json
from pathlib import Path
from rph_core.utils.avgflow_interface import expected_symbols

job = Path('<job>')
m = json.loads((job / 'generation_manifest.json').read_text())
assert m['schema_version'] == 'avgflow_generation.v1'
assert m['complete'] and m['n_accepted'] >= m['target_accepted']
assert tuple(m['symbols']) == expected_symbols(m['smiles'])   # 原子序 identity
print(m['n_frames'], m['n_accepted'], m['accepted_sha256'])
PY
```

关键断言清单：
1. `generation_manifest.schema_version == "avgflow_generation.v1"`（切回成功后不应出现 `l4_generation_manifest.v1`）。
2. `engine == "avgflow"`、`resource_class == "gpu"`、CPU 侧 `evidence.stereo.raw_gate_stage == "gpu"`。
3. `accepted.xyz` 帧数 = `n_accepted`；`raw.xyz` 帧数 = `n_frames`；两 hash 均可复算。
4. `n_accepted >= target_accepted`；`yield_tier` 为 `low_yield|normal`。
5. `conformers.xyz` 帧数 = `n_conformers` = `conformers.energies` 行数；最终 stereo 100%。
6. 不允许 CREST 生成残留：`qc_asset` 中不应同时出现 CREST 的 `l4_generation_manifest.v1` 与新 AvgFlow 资产（同 species 两份 done 会触发 F2 守卫，见设计 §4.6）。

### 8.4 AvgFlow vs CREST GFN-FF：契约等价性与差异

> 本节 CREST 侧的行号指向工作树未提交文件 `rph_core/v5/planning/conformer/crest_generate.py`，行号为 2026-12-08 23:30 快照；切换提交后可能漂移，引用时以函数名为准。

等价性（切回后下游零改动的原因）：

| 契约点 | AvgFlow（归档） | CREST GFN-FF（当前默认） |
|---|---|---|
| 交换文件 | `raw.xyz` / `accepted.xyz` / `stereo.jsonl` / `generation_manifest.json` | **同名同义**（`crest_generate.py:1-20`） |
| 下游输入 | `conformer_search` 优先消费 `accepted.xyz` + manifest（`prefiltered=True`），只做 post-opt gate | 同左（`refine.py:495-571` 未按 engine 分支） |
| target 门禁 | `target_accepted=256`；不足 → `low_stereo_yield` | 同左（`crest_generate.py:509-523`） |
| 镜像救援 | 写镜像坐标进 accepted | 复用同一 `filter_raw_frames` |
| 原子序 | `AddHs(mapped_smiles)` identity | 同左（`crest_generate.py:332-336, 410-415`） |
| 原子数/元素/立体 preflight | 35 元素、<100、单片段、显式立体 | 同左（显式共享 `AVGFLOW_ELEMENTS`，`crest_generate.py:57-60`） |
| 资产映射 | `raw_xyz/accepted_xyz/stereo_jsonl/generation_manifest/log` | 同左（`executor.py:2435-2456` 未改） |
| F2 | 只读 `conformer_search` 的 `conformers.xyz` | 同左 |

差异（切回/审计时必须知道）：

| 差异点 | AvgFlow（归档） | CREST GFN-FF（工作树默认） |
|---|---|---|
| `resource_class` | `gpu` | `cpu` |
| 生成机制 | 预训练流模型直接采样坐标 | CREST iMTD-GC（`-gff`）搜索 + GFN-FF 优化 |
| 原始帧语义 | 未优化的模型几何（无能量） | GFN-FF 优化后的几何，帧注释带绝对能量 |
| `accepted.xyz` 过滤 | 只做 stereo gate | stereo gate **且** GFN-FF 6 kcal 预选（`preselect_window_kcal`） |
| manifest schema | `avgflow_generation.v1` | `l4_generation_manifest.v1`（字段更多：`ewin_kcal/preselect_window_kcal/crest_wall_s/returncode/energies_hartree/relative_energies_kcal/energy_source`；`rounds=[]`） |
| 自适应/停止 | 多轮 2048，达到 target 即停；raw 上限 16384 | 单次 CREST 搜索；target 是**下限检查**，不存在「补轮」概念 |
| resume/检查点 | 逐轮 `round_XXXX` + job 级复用（不碰 GPU） | **无检查点**：每次重新跑 CREST；CPU 侧仍按义务 `--resume` 复用 done 资产 |
| GPU 锁 | `<out>/.avgflow_gpu.lock` | 无（CPU 搜索不需要） |
| seed 语义 | JAX key + np seed（`job_seed`/`np_seed`） | RDKit ETKDG seed（默认 `0xC0FFEE=12648430`） |
| 设备字段 | `device: gpu` | `device: cpu` |
| `engine_version` | `64M (ICML 2025)` | `v5.engine_versions.crest`（3.0.2） |
| 失败诊断 | `avgflow.log` + round 诊断 | `crest/crest.out/crest.err` + manifest `error` |
| 成本证据 | 41 原子 4096 帧 1139 s；54 原子 10240 帧 2592 s（本机 GPU） | 68 原子 CREST GFN-FF 35.0 min（底物）/17.7 min（产物）（`.v5_local/crest_gfnff_bench/HANDOFF.md`） |
| 口径配套（CPU 侧） | Free-energy（HF-3c+mRRHO），normal，HF-3c SP | 电子能（无热化学），tight，r2SCAN-3c SP |

结论：**两条生成路径在「四文件 + accepted 消费」上等价，可以互相替换而不动 `conformer_search`/F2；差异集中在产生方式、accepted 的预选窗口、resume 能力和 manifest schema。** 切回 AvgFlow 时，CPU 侧若仍保持电子能口径，属于「混合口径」，务必在 evidence/F2 provenance 里能区分（当前 `conformer_ensemble.energy_basis` 会分别写 `hf3c_plus_mrrho` / `gfn2_electronic`）。

---

## 9. 已知风险与限制

> 只列**文档或代码里明确存在**的项；每条带来源。

| # | 风险/限制 | 具体表现 | 来源 |
|---|---|---|---|
| 9.1 | dry-run 资产不可用于科学结论 | `conformer_generate` dry-run 是 `status="skipped"`、`files=[]`、`evidence.not_executed=true`；但 `conformer_search` 的 dry-run `_evidence_payload` 仍会生成 **synthetic** 的 `n_conformers/n_retained/relative_energies_kcal`；F2 `asset_is_usable` 只按 `status=="done"` 判定，尚无 `synthetic` 守卫 | `assets.py:472-489, 517-537, 659-667`；设计 §0.5.2 第 80 行、§6.3 失败矩阵 |
| 9.2 | 生成本身不含能量 | AvgFlow 只出坐标；GFN2 opt 是唯一可靠的能量来源；SP/FF 预筛/loose opt 均被实测否决 | 设计 §2.3、§2.3.1；本档 §7.7 |
| 9.3 | 立体化学盲区 | 模型对绝对构型/E-Z 不可见（源码 `chiral_tag` 未进特征），必须逐帧过滤 + 镜像救援 + opt 后无条件复检；低产率物种（3 中心 + E/Z ≈19%）会 failed | 设计 §2.4；ADAPTER_MEMO §0；`row_036_adaptive` product pass_rate 0.0278 实测 |
| 9.4 | GPU 产率不确定、无 CREST fallback | 纯替换：GPU/CUDA 缺失 exit 10、OOM exit 11、checkpoint exit 13、低产率 exit 14，全部 hard-fail；不复用 CREST 兜底 | `avgflow_interface.py:41-45, 554-565`；`qc_jobs.py:555-574` |
| 9.5 | `single_point` 实际只跑 best | `conformer_scope="ranked_retained_conformers"` 是死元数据；L4 只对 `best_conformer` 跑 1 个 SP；dry-run 的 `per_conformer/ranked` 是假阳性 | 设计 §1.2 第 304 行、§10 第 1 条；`executor.py:2504-2556`；`assets.py:538-548` |
| 9.6 | `v5.avgflow.gpu_lease_seconds` 从未被读取 | 代码里无任何读取点（grep 只命中 config）；锁实际从生成开始持有到 subprocess 结束，不是「按轮租约」 | `config/defaults.yaml:838`；grep 实测；`avgflow_interface.py:522-537` |
| 9.7 | generation config 的 `checkpoint_path` 是错的（相对路径 + 旧文件名） | yaml 写 `./checkpoints/avgflow_64m_ckpt.pkl`，盘上是 `avgflow_64m.pkl`；只有 CLI `--checkpoint` 生效 | `avgflow_64m_gen.yaml`；`avgflow_generate.py:253-299` |
| 9.8 | 13 物种同进程曾 OOM | `bench_run.log` 第 4 个物种后 `RESOURCE_EXHAUSTED`（~2.19 GB 分配失败），拆 4+9 跑；batch 64→32→16 fallback 未实测 | 设计 §6.1 第 1119 行、§6.3 |
| 9.9 | 权重不能进公开仓库 | 4 个 pkl 共 3.1 GB，NVIDIA Open Model License；公开仓库只能存路径/hash | 设计 §2.5；`.git/info/exclude` |
| 9.10 | 覆盖率天花板 | 8192 帧平均 97.9%，`052_1`（40 盆地）仅 78%；柔性强物种 16384 上限也不保证 | 报告 §4/§5.2；设计 §3.5 |
| 9.11 | 下游 ML 需重训 | L4 系综从「GFN2 电子能 ≤1000 帧」变为「自由能 top100」后，F2 特征分布变化，`energy_basis` 必须进 provenance，基线要重算、模型要重训 | 设计 §1.3、§10 决策记录；计划 Phase 6 |
| 9.12 | 串行硬规则 | 同一 `--out` 同时只允许一个 `run_pending`；GPU 完成后才启动 CPU；并行会破坏 `_flush_assets`（写前不重读） | 设计 §6.1；计划 §4.1 |
| 9.13 | SQLite ledger 在 NFS 上不安全 | SQLite WAL 不适用于共享盘；应用 `journal_mode=DELETE` 或把 ledger 放本地 | 设计 §6.1 第 1122 行；计划 §4.4 |
| 9.14 | 显式立体中心 preflight 会拒绝一部分真实物种 | `row_013` 因 atom 8 未指定手性，4 个 generate 全部 failed（未烧 GPU） | 本档 §7.4 实测 |
| 9.15 | 早期 smoke 的 `rounds_generated` 与 manifest 不一致 | 见 §7.1 注：旧 launcher 产物；以 manifest `rounds`/`n_frames` 为准 | 实测 |

---

## 10. 未验证 / 存疑清单

1. **基准报告内部数字冲突**（未复算）：
   - 报告 `:17-22`：13 物种 293.9 min（4.9 h），加速 11.2×；设计 §2.4 第 418 行：按 13 物种重算为 7.2 h vs 55.1 h ≈7.6×，按有效产率打折 ~3.8×，且「4.9 h 是 9 物种」。
   - 报告 `:137-139`：8192 帧/分子 21–23 min；本机 `row_036` 实测约 3.9–4.1 帧/s（8192 ≈33–40 min）：**报告偏乐观**。
   - 设计附录 A `:1396`：8192 为 25.2–41.0 min（与「~4 帧/s」一致），但与报告 §6 的 21–23 min 冲突。
2. **`adaptive_smoke*` 的 `decision.rounds_generated`**（2/4）与 manifest `rounds`（1/2）不一致；判定为 b577110 之前的旧 launcher 产物，**生成时的具体代码版本未验证**。
3. **切换 commit**：本会话的默认口径切换尚未提交；没有 commit hash，`git status` 只证明工作树状态。切换后的测试已由实现方执行：V5 子集 **276 passed**、V4 CI 子集 **40 passed**（`tests/test_v5_crest_generation.py` 新增 18 个用例）；但仓库层面仍以未提交工作树为准。
4. **CREST 生成路径的真实 CPU 成本/产率**：HANDOFF 有 68 原子底物 35.0 min / 6 kcal 609 帧的基准。本仓库真实 L4 run 已复现底物侧（10 核 LSF，`sp_row_035_1`：CREST GFN-FF 1832 s、3790 帧、stereo 全过、6 kcal 585 帧）；产物侧仍未复现。完整报告见 `.v5_local/l4_electronic_bench/REPORT.md`。
5. **`conformer_search` 的 `n_seeds_raw` 语义**：CPU evidence 里是 GPU 实际生成帧数（285/435/4096），不是 256；`n_accepted_stereo` 是 stereo 合法数（285/435），两个字段名相近，F2/报告引用时勿混。
6. **`truncated` 的语义**：`conformer_ensemble.select_candidates` 里 `truncated = len(retained) < len(basins)`（即被 6 kcal 窗裁掉盆地），**不是**「超过 1000 帧被截断」；`n_capped` 才表示 1000 cap（`row_036` 的 101/130 都是 `truncated=true, n_capped=false`）。与设计文档部分表述可能不一致（未逐条核对）。
7. **GPU 型号/驱动只在报告与本机 `nvidia-smi` 中出现**；manifest 不记录 GPU 型号（只记录 `jax_version`/`device`），因此换卡后的可复现性边界未验证。
8. **`avgflow_64m_gen.yaml` 的 `max_n: 200`** 与 launcher 的 `max_n=natoms` 不一致，但 launcher 的构造以 CLI 传入的 `natoms` 为准；yaml 中的 `max_n/batchsize` 只是训练配置残留（读码结论，未运行验证）。
9. **F2 对 `hf3c_plus_mrrho` 的消费** 只在设计/`test_v5_features.py` 层验证过；本档没有执行 `rph-f` 端到端。

---

## 11. 参考文件索引

### 11.1 代码

| 路径 | 作用 |
|---|---|
| `rph_core/utils/avgflow_interface.py` | AvgFlow subprocess 边界（核心，657 行） |
| `scripts/v5/avgflow_generate.py` | 唯一 import JAX/Flax 的 launcher（636 行） |
| `rph_core/v5/planning/conformer/generate.py` | GPU job 编排（engine-neutral；切回后 AvgFlow 分支） |
| `rph_core/v5/planning/conformer/refine.py` | CPU 精修流水线（1006 行） |
| `rph_core/utils/qc_jobs.py` | `run_conformer_generate`（:399）/`run_xtb_ensemble`（:446）/`run_conformer_search`（:555） |
| `rph_core/v5/planning/executor.py` | `_run_conformer_generate`（:1780）/`_run_conformer_search`（:1862）/`build_real_asset`（:2410+） |
| `rph_core/v5/planning/profiles.py` | L4 计划、`_JOB_SPEC_FIELDS`、avgflow 参数身份（:399-431） |
| `rph_core/v5/planning/obligations.py` | 义务展开与 `_JOB_SPEC_CACHE_FIELDS` |
| `rph_core/v5/planning/runner.py` / `cli.py` / `bin/rph-c` | `--class`、`--resume`、`--recompute` |
| `rph_core/utils/stereo_filter.py` | 目标立体、镜像救援、post-opt 复检 |
| `rph_core/utils/conformer_ensemble.py` | 去重/能量窗/多帧写出 |
| `rph_core/utils/thermo_ensemble.py` | HF-3c + mRRHO、hit guard、`thermo.json` |
| `rph_core/v5/planning/assets.py` | `qc_asset.v1` 组装与校验 |
| `rph_core/v5/planning/conformer/crest_generate.py`（工作树新文件） | CREST GFN-FF 生成（切回 AvgFlow 后不参与） |

### 11.2 配置 / 文档

| 路径 | 内容 |
|---|---|
| `config/defaults.yaml` | `v5.avgflow`（:822）、`engine_versions`（:838）、`planning.conformer`（:940）、`levels.L4`（:947-1052） |
| `docs/V5_L4_AVGFLOW_WORKFLOW_DESIGN.md` | 1429 行设计稿：§0.5.6 当前口径、§2 模型边界与实测、§4 数据契约、§5 配置、§6 调度/失败、§8 验收 |
| `docs/V5_L4_AVGFLOW_DEVELOPMENT_PLAN.md` | 734 行开发计划：§3.2 job 契约、§4.3 断点矩阵、§5 数据契约、§6 配置、§9 风险 |
| `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md` | `qc_asset.v1` 契约、L4 两 job 口径（§L4 状态 :212-239） |
| `docs/v5_audit/V5_STAGE1_STATUS.md` | V5 总体状态（L4 条目） |
| `.ds_scratch/AVGFLOW_BENCHMARK_REPORT.md` | 13 物种/8192 构象/1070 Ti 基准（179 行） |
| `.ds_scratch/avgflow_wf_probe/ADAPTER_MEMO.md` | 适配器三句话结论、原子序/立体化学实测 |
| `.ds_scratch/avgflow_wf_probe/coverage/COVERAGE_MEMO.md` | 盆地回收曲线（前 K 帧精修） |
| `.ds_scratch/l4_surface/SURFACE_MEMO.md` | 早期集成面审计（历史，部分结论已被双 job 实现取代） |
| `.v5_local/crest_gfnff_bench/HANDOFF.md` | 切换后 CREST GFN-FF 口径的规格与实测锚点 |
| `AGENTS.md` | V5 包地图、L4 两 job 契约、测试命令 |

### 11.3 实测产物（gitignored，本机保留）

| 路径 | 内容 |
|---|---|
| `.v5_local/adaptive_smoke/` | 自适应 GPU smoke（CCO，8 帧/8 合法） |
| `.v5_local/adaptive_smoke_chiral/` | 含手性 smoke（15 原子，16 帧/9 合法，mirror 3） |
| `.v5_local/adaptive_cpu_smoke/` | CPU 精修 smoke（9 accepted → 3 G 帧） |
| `.v5_local/real_task_test/row_036_adaptive/runs/L4/` | 真实 LSF 双 job 全链（current 口径，823 MB） |
| `.v5_local/real_task_test/row_036_avgflow/runs/L4/` | 旧固定 4096 口径对照（含 product low_yield 失败） |
| `.v5_local/real_task_test/row_013_avgflow/runs/L4/` | preflight stereo 拒绝样本 |
| `.v5_local/exec_smoke/` | 早期链路冒烟（字段不全，仅历史） |
| `.ds_scratch/bench/`、`.ds_scratch/bench_results.json`、`bench_catalog.json` | 13 物种 8192 帧 npy/结果/清单 |
| `.ds_scratch/avgflow_wf_probe/{gfnff,hf3c150,mrrho150}_results.json` | GFNFF/热化学探针原始数字 |

### 11.4 复现/校验命令速查

```bash
# checkpoint / config 哈希
sha256sum .ds_scratch/avgflow/checkpoints/avgflow_64m.pkl \
          .ds_scratch/avgflow/config/generation_config/avgflow_64m_gen.yaml

# 复核某个生成 manifest 的 raw/accepted hash 与帧数
python - <<'PY'
import hashlib, json, pathlib
job = pathlib.Path('.v5_local/adaptive_smoke')
m = json.loads((job/'generation_manifest.json').read_text())
h = lambda p: 'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest()
assert h(job/'raw.xyz') == m['raw_sha256']
assert h(job/'accepted.xyz') == m['accepted_sha256']
print('manifest OK', m['n_frames'], m['n_accepted'], m['target_accepted'])
PY

# 环境
.ds_scratch/envs/avgflow/bin/python -c "import jax; print(jax.__version__, jax.default_backend(), jax.devices())"
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
```

---

## 附录 A：本档关键数字一览（便于快速核对）

| 数字 | 值 | 来源 |
|---|---|---|
| HEAD | `e9a77ea438787b758124a9face0ede51b1f5c8c3` | `git rev-parse HEAD` |
| 已提交的最后一个 AvgFlow 特性 | `b577110`（自适应 GPU stereo gate） | `git log` |
| checkpoint sha256 | `a1fbf112733b1c57459595c4396bd8675f2343553c7bbe2a26deace24973da00` | `sha256sum` / manifest |
| checkpoint 大小 | 950,429,730 B（≈906.4 MiB） | `stat` |
| generation config sha256 | `c70222905ff5ad89404d1d63c56b442b8b445a15b95a5c59cea3d81cfa590d99` | `sha256sum` |
| 参数量 | 63,978,978 | `adaptive_smoke/avgflow.log` |
| target / raw 上限 / 轮大小 | 256 / 16384 / 2048 | `config/defaults.yaml:972-974` |
| 真实 LSF GPU 墙钟 | active 1139.2 s（4096 raw/435 acc）；product 2592.1 s（10240 raw/285 acc） | row_036_adaptive manifests |
| 真实 LSF CPU 墙钟 | active 365.0 s（435→435 opt→101 G）；product 837.9 s（285→285→130 G） | row_036_adaptive `qc_asset.v1.json` |
| 旧口径失败证据 | product 4096 raw 仅 89 stereo accepted < 128 → failed | row_036_avgflow `run_manifest.v1.json` |
| 基准覆盖率 | 8192: 97.9%（11/13 完整）；4096: 94.2%（10/13） | `AVGFLOW_BENCHMARK_REPORT.md:80-90` |
| SP vs opt Spearman | 0.566（≈0.57） | 设计 §2.3/附录 A |
| GFN2 opt 负载中位 | 18.25 s/构象（p90 33 s，20 并发） | 附录 A |
| 立体产率样本 | 3 中心 + E/Z ≈19%（镜像救援后 28.5%） | 附录 A |

*本档只写这一个文件；未改代码、未改配置、未 commit、未运行 GPU/QC 任务。*
