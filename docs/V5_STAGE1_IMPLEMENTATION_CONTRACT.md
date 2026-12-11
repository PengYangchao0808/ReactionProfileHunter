# RPH V5 第一阶段实现契约（开发用）

> 本文件是 `docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md` 的**实现层契约**：把四个开发
> Agent（P/C/F/T）的交付物、交换格式、CLI 与验收方式固定下来，保证四条线可以
> 并行开发并在 M0 集成点拼装。计划正文与本文冲突时，以计划正文的科学要求为准；
> 本文只细化文件/接口/字段，不改变科学口径。

版本基线：`main @ 3abbaec` + `docs(v5)` 计划提交；V5 包版本 `5.0.0-stage1`。

> **2026-12-04 状态更新（不同于本文最初的非目标）**
>
> 1. 真实执行已实现并跑通：`rph-c run --real` 经
>    `rph_core/v5/planning/executor.py` 路由到 `rph_core.utils.qc_jobs`；
>    row_039 与 row_051 的 L4/L3/L2 全部 `complete`（各 14/6/4 个义务，0 failed）。
>    §0「非目标」中「真实 QC 作业执行」一条不再成立，保留作为历史。
> 2. **四档协议已由项目负责人确认为标准口径**（取代计划表里的 r²SCAN-3c 全表设想）：
>    L4 = AvgFlow 64M GPU 生成 + GFN2-xTB 精修 + HF-3c/GFN2-mRRHO 自由能（**2026-12-11 起默认改为 ETKDGv3 + GFN-FF 生成 + GFN2 tight 精修 + 电子能排序 + r²SCAN-3c 单点，见 §3.2 L4 行与 `docs/V5_L4_ELECTRONIC_ENERGY_CALIBER.md`；CREST GFN-FF 曾于 2026-12-08 为默认，因 138–139 原子底物 23 h 未完成而切换为可选引擎；AvgFlow 路径保留**）；L3 = XTB2 PEB + OptTS/NumFreq + r²SCAN-3c SP；
>    L2 = B97-3c Opt/OptTS/Freq/IRC + r²SCAN-3c 主单点 + wB97M-V/def2-TZVPP 桥接单点；
>    L1 = ωB97X-D4/def2-SVP + revDSD-PBEP86-D4/2021（仅锚点）。全部气相。
>    正文 §3.2 的方法说明以下表为准。

---

## 0. 范围与非目标

**本期实现**（可离线验证的代码）：

1. **T**：工作簿导入 → 观测/标签/分组资产；`import-workbook`、`fit`、`evaluate`、
   `coverage` 四个命令与训练基线 B0–B3、选择性建模、消融、OOF。
2. **P**：`compile_graph()` 与 `reaction_graph.v1.json`；物种/基元边/路径编译、
   化学守恒与映射检查、不守恒清单、内容哈希。
3. **C**：V5 理论 profile（L4/L3/L2/L1）、`plan_jobs()`/`run_pending()`、
   `qc_asset.v1.json`、SQLite 作业台账（幂等/租约/重试）、资产证据校验。
4. **F**：独立 `rph_features` 包：F1–F4 特征提取、缺失语义、parquet 导出。
5. M0 集成样例 + 四线契约测试；修复计划 §8 记录的 4 个 V4 回归失败。

**非目标**（需要 WSL/ORCA/CREST/XTB 与真实算力，本期只保留执行钩子与文档）：

- 真实 QC 作业执行与全表 L2/L3/L4/L1 计算；真实 ORCA/CREST 冒烟。
- 真实工作簿产出的训练结果（本地跑通审计与导入，产物不入库）。
- `RPH_Postprocess` 外部仓库的接入。

**数据安全红线**：本仓库是公开仓库。真实工作簿
（`[3+2]dataset-20261130.xlsx`，SHA-256 `ec6ae00a…40eaf`）**不得**提交入库，
也不得把其中的 SMILES/产率/DOI 写进测试夹具或文档。测试一律使用**合成数据**；
真实数据审计的产物只写到 `.v5_local/`（已 gitignore）。

---

## 1. 环境与命令

```powershell
# 解释器（仓库根下已建好的虚拟环境，勿重装）
.\.venv\Scripts\python.exe

# 测试（从仓库根执行）
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\python.exe -m pytest -q tests/test_v5_<你的模块>.py   # 单文件
```

依赖（已装入 `.venv`）：numpy、scipy、pandas、pyarrow、scikit-learn、openpyxl、
rdkit、pydantic、pyyaml、pytest、rich、matplotlib、networkx。**不要**联网安装新包；
若确需新依赖，先写进 `requirements.txt` 并告知 lead。

pyGSM（V5 `path_scan` 逆向 SE-GSM）**不在 `.venv` 里**，而是装在仓库本地的独立
环境 `.v5_local/tools/pygsm-venv`，入口为
`.v5_local/tools/pygsm-venv/bin/gsm`，由 `executables.gsm.path` 指向；安装细节、
numpy<2 / setuptools<81 约束和真实验收记录见
[`V5_GSM_INSTALL.md`](V5_GSM_INSTALL.md)。该目录是 host-local 产物（gitignored），
新克隆需按该文档重装。

代码规范沿用仓库 `AGENTS.md`：

- 绝对导入 `rph_core...` / `rph_features...` / `rph_ml...`；禁止多级相对导入。
- `pathlib.Path`；库代码用 `logging.getLogger(__name__)`，**禁止 `print()`**
  （CLI 层可以用 `print` 输出人类可读摘要）。
- JSON 写入使用 `rph_core.v5.contracts.write_json`（原子写）。
- 不要在库代码里调用 ORCA/CREST/xTB 子进程；执行入口统一留在 C 的 executor。

---

## 2. 目录与所有权（写作用域）

| 所有者 | 路径 | 说明 |
|---|---|---|
| lead | `rph_core/v5/contracts.py`、`rph_core/v5/__init__.py`、`rph_core/v5/cli_common.py`、`bin/`、`tests/conftest.py`、`tests/v5_fixtures/m0/`、`tests/test_v5_contracts.py`、`tests/test_v5_m0_integration.py`、`docs/`、`README*`、`CHANGELOG.md`、`requirements.txt`、`.gitignore` | 契约、CLI 外壳、集成与文档 |
| P | `rph_core/v5/mechanism/**`、`tests/test_v5_mechanism.py`、`tests/v5_fixtures/mechanism/**` | 化学定义/S0/反应图 |
| C | `rph_core/v5/planning/**`、`config/defaults.yaml`（仅新增 `v5:` 段）、`tests/test_v5_planning.py`、`tests/v5_fixtures/planning/**`；另可修 `tests/test_v4_variant_orchestration.py`、`tests/test_s0_record_restore.py` 的测试构造（不得改变 V4 行为） | 规划/执行/资产 |
| F | `rph_features/**`、`tests/test_v5_features.py`、`tests/v5_fixtures/features/**` | 特征提取 |
| T | `rph_ml/**`、`tests/test_v5_ml.py`、`tests/v5_fixtures/ml/**`、`scripts/v5/audit_workbook.py` | 导入/训练/覆盖 |

**只有 lead 可以改**：`pytest.ini`、`pyrightconfig.json`、`tests/conftest.py`、
`README*`、`CHANGELOG.md`、`requirements.txt`、`.gitignore`、`rph_core/v5/contracts.py`，
以及其它 Agent 作用域内的文件。跨域需求先在自己的报告里提出。

---

## 3. 交换格式

### 3.1 P：`reaction_graph.v1.json`

```jsonc
{
  "schema_version": "reaction_graph.v1",
  "graph_id": "rg_<12hex>",          // 由 content 决定（稳定）
  "revision": 1,
  "created_utc": "2026-11-30T12:00:00Z",
  "reaction_type": "[3+2]",
  "template": {"name": "...", "steps": 1, "bond_edits_per_step": 2},
  "source": {"rows": ["row_003", ...]},          // 仅来源行号，不含标签
  "species": [
    {"species_id": "sp_...", "role": "precursor|active_species|dipolarophile|complex|intermediate|ts|product|byproduct",
     "smiles": "...", "mapped_smiles": "...", "canonical_smiles": "...",
     "formula": "C7H9NO", "charge": 0, "multiplicity": 1,
     "stereo_defined": true, "identity_hash": "sha256:...",
     "origin": {"precursor_species_ids": [...]},
     "provenance": {"source_rows": [...], "approved_edit_id": "...", "note": "..."}}
  ],
  "steps": [
    {"step_id": "st_...", "pathway_id": "pw_...", "reactants": ["sp_a", "sp_b"], "products": ["sp_p"],
     "bond_edits": [{"op": "form|break|change_order", "a": 3, "b": 7, "order": 1.0,
                     "a_smiles_idx": 3, "b_smiles_idx": 7, "a_xyz_idx": 3, "b_xyz_idx": 7}],
     "atom_map_pairs": [[3, 7]],
     "transition_state_id": "sp_ts",
     "template_rule": "nitrone_3_2_two_sigma_bonds",
     "review_status": "approved"}
  ],
  "pathways": [
    {"pathway_id": "pw_...", "kind": "main|competitive|alternative|side_reaction|stereo_branch|regio_branch",
     "product_species_id": "sp_p", "step_ids": ["st_..."], "source_rows": ["row_003"],
     "endpoint_basis": "explicit_product",       // 只用显式产物结构确认分支
     "review_status": "approved", "notes": "..."}
  ],
  "review": {
    "unresolved": [{"source_row_id": "row_004", "reason": "no_conserved_edge"}],
    "divergent_pairs": [{"source_row_id": "...", "precursor_formula": "...", "product_formula": "...", "reason": "formula_mismatch"}],
    "pending_branches": [{"source_row_id": "...", "reason": "dr_value_not_evidence"}]
  },
  "content_hash": "sha256:<hex>"     // content_hash(graph) 排除 provenance/review/source/created_utc/content_hash
}
```

**P 的公开 API**（`rph_core/v5/mechanism/api.py`）：

```python
def compile_graph(structure_candidates: Mapping[str, Any],
                  approved_edits: Mapping[str, Any],
                  template: str | Mapping[str, Any] = "[3+2]",
                  *, revision: int = 1) -> dict: ...
def load_candidates(path: Path) -> dict
def load_approved_edits(path: Path) -> dict
def write_graph(graph: Mapping[str, Any], path: Path) -> Path
def read_graph(path: Path) -> dict
def graph_content_hash(graph: Mapping[str, Any]) -> str
```

- `structure_candidates`：`{"schema_version": "structure_candidates.v1", "rows":
  [{"source_row_id", "experiment_id", "substrate_smiles", "product_smiles", "doi"?}]}`
  （T 的导入器按列投影产出；P 不消费产率/dr/条件）。
- `approved_edits`：人工/审计核定的化学决定：
  ```jsonc
  {"schema_version": "approved_edits.v1",
   "edits": [{"edit_id": "ed_003", "source_row_id": "row_003", "approved": true,
              "reaction_type": "[3+2]",
              "species": [{"species_id": "...", "role": "active_species", "smiles": "...",
                           "mapped_smiles": "...", "charge": 0, "multiplicity": 1,
                           "origin": {"precursor_species_ids": [...]}}],
              "steps": [{"step_id": "...", "reactants": [...], "products": [...],
                         "bond_edits": [...], "transition_state_id": "..."}],
              "pathways": [{"pathway_id": "...", "kind": "main", "product_species_id": "...",
                            "step_ids": [...]}],
              "review_status": "approved", "notes": "..."}]}
  ```
- 表内没有核定化学信息的行进入 `review.unresolved` / `divergent_pairs`，**不得**
  伪造边。`#31` 这类一条来源两个显式产物的行必须产生两条 pathway。
- 内容哈希不得随条件/标签/来源行变化；`content_hash` 是 graph 子集哈希，
  测试需覆盖“改标签/来源行备注后 hash 不变”。

### 3.2 C：`qc_asset.v1.json`

```jsonc
{
  "schema_version": "qc_asset.v1",
  "run_id": "v5-20261130T120000Z-ab12cd",
  "profile_id": "v5_L2_r2scan3c_irc_v1",
  "graph_id": "rg_...",
  "assets": [
    {"asset_id": "qc_<12hex>", "species_id": "sp_...", "step_id": null,
     "conformer_id": "conf_0001", "profile_id": "...", "level": "L4|L3|L2|L1",
     "job_type": "conformer_generate|conformer_search|geometry_opt|ts_opt|frequency|single_point|irc|peb_scan|path_scan",
     "role": "precursor|active_species|...", "status": "done|failed|missing|superseded|skipped",
     "geometry_sha256": "<sha256>", "engine": "avgflow|crest|xtb|orca|gaussian", "engine_version": "6.1",
     "units": {"energy": "hartree", "distance": "angstrom"},
     "files": [{"kind": "input_xyz|opt_xyz|raw_xyz|accepted_xyz|stereo_jsonl|generation_manifest|freq_out|sp_out|irc_out|log", "path": "assets/.../opt.xyz", "sha256": "<hex>"}],
     "energy": {"method": "r2SCAN-3c", "basis": null, "hartree": -123.456, "reference": "gas"},
     "evidence": {"frequencies_cm1": [..], "n_imag": 0,
                  "irc_endpoints": {"forward": "...", "reverse": "..."},
                  "endpoint_ok": true, "ts_mode_valid": true},
     "error": null, "created_utc": "..."}
  ]
}
```

**C 的公开 API**（`rph_core/v5/planning/api.py`）：

```python
def load_profile(level: str, config: Mapping[str, Any] | None = None) -> dict
def plan_jobs(graph: Mapping[str, Any], profile: Mapping[str, Any]) -> list[dict]   # obligations
def run_pending(obligations: Sequence[Mapping[str, Any]], resources: Mapping[str, Any],
                *, out_dir: Path, graph: Mapping[str, Any],
                executor: Mapping[str, Any] | None = None, resume: bool = False,
                config: Mapping[str, Any] | None = None,
                prior_dirs: Sequence[Path] = (),
                resource_class: str | None = None) -> dict
def read_assets(path: Path) -> dict
def validate_assets(asset_file: Mapping[str, Any], graph: Mapping[str, Any] | None = None) -> dict
```

- `plan_jobs` 展开顺序：先物种（L4：每个 active species **和每个 product** 各一条
  `conformer_generate`（默认 CPU/ETKDGv3 + GFN-FF；`engine: crest` 为 CREST GFN-FF 全搜索，
  `engine: avgflow` 时是 GPU 且只产 raw 帧）
  + 一条 `conformer_search`（CPU，依赖前者，产最终构象系综）+ 一条 `single_point`
  （依赖 search，默认 ORCA r²SCAN-3c）——反应物系综给 F2 的预组织
  描述符，产物系综让产物能量是「构象最低点」而不是一次嵌段猜测；L2/L1：R/INT/P 的 geometry_opt+freq；TS 的
  ts_opt+freq+irc），再逐路径逐基元边。
  每条 obligation 至少含：`obligation_id, job_key, level, profile_id, job_type,
  species_id, role, step_id, pathway_id, expected_artifacts, depends_on, status,
  priority`。`job_key` 必须由 `contracts.hash_json` 决定（缓存键），同输入重复
  `plan_jobs` 结果逐字节一致。
- `run_pending` 默认 **dry-run**：不启动任何 QC 进程，按 obligation 生成
  `qc_asset.v1.json` 资产条目（`status: done`；GPU `conformer_generate` 在 dry-run 下
  为 `skipped`、`files=[]`、`evidence.not_executed=true`，绝不伪造帧数；`files` 为相对路径，
  `evidence` 带合成证据），并写 SQLite 台账实现幂等/租约/重试；`executor` 可注入
  `{"kind": "dry_run"}` 或 `{"kind": "qc"}`（真实执行，经 `executor.py` 路由到
  `qc_jobs`）。**当前 L4 状态**：`conformer_generate` 支持三个引擎——默认 ETKDGv3 +
  GFN-FF（CPU，2000 seeds 逐 seed 松弛 + 6 kcal 预选，写四文件契约；不跑 raw/post-opt
  stereo gate，靠 `enforceChirality`）、CREST GFN-FF（CPU，一次搜索 + stereo gate +
  6 kcal 预选）与 AvgFlow 64M（GPU 子进程边界、逐轮自适应 stereo gate、
  checkpoint/resume）；CPU `conformer_search`
  （`qc_jobs.run_conformer_search` → GFN2 tight/post-opt/dedup/6 kcal →
  `electronic_energy_only` 或 `free_energy_only` 口径）均已实现，无 `NotImplementedError`；
  产率不足时失败，绝不回退到另一种生成引擎。
  `resource_class` 只过滤执行，不进 `job_key`；`resume=True` 时已完成 `job_key` 不重算。
- 资产证据校验：minimum 0 个虚频、TS 恰好 1 个目标虚频、IRC 两端身份匹配、
  energy 单位 hartree、`files` 路径相对；S4 失败不得覆盖可用 S3 资产（用
  superseded 状态表达）。
- V5 profile 的方法/基组必须来自 `config/defaults.yaml` 的新增 `v5:` 段。
  标准口径（2026-12-04 确认，`b78a5bf` 起）：

  | 等级 | 几何/频率 | 单点 | 备注 |
  |---|---|---|---|
  | L4 | **ETKDGv3 + GFN-FF** 生成（6 kcal 预选）+ GFN2-xTB **tight** 精修 | **r²SCAN-3c** 单点（最低电子能构象） | 产物也做构象系综；`retention_rule: electronic_energy_only`；默认关闭 raw/post-opt stereo gate（信任 `enforceChirality`）；CREST GFN-FF（`engine: crest`）与 AvgFlow 64M（`engine: avgflow`）保留 |
  | L3 | XTB2 PEB 扫描 + OptTS/NumFreq | **r²SCAN-3c** | 快速通路，不当结论用 |
  | L2 | **B97-3c** Opt/OptTS/Freq + 双向 IRC；TS 初猜为**逆向 SE-GSM**（pyGSM/GFN2-xTB，PEB 回退） | **r²SCAN-3c** 主 + **wB97M-V/def2-TZVPP** 桥 | wB97M-V 只作相对值 |
  | L1 | ωB97X-D4/def2-SVP Opt/OptTS/Freq | revDSD-PBEP86-D4/2021 + def2-TZVPP/C | 仅预登记锚点 |

  V5 的 `profile_id` 独立于 V4 `FidelityProfile`，但要复用 `FidelityProfile`
  的字段组织方式（不要改 V4 行为）。交付时写「L2（B97-3c 几何 / r²SCAN-3c SP /
  wB97M-V 桥）」，不要裸写「L2」，因为等级标签不再唯一决定方法。
- **气相是 V5 的默认口径**：`v5.planning.default_solvent` 与各 job 的 `solvent: ""`
  表示不加隐式溶剂；ORCA 路由不出现 `CPCM(...)`，CREST/xTB 不出现 `--alpb`。
  一旦写回溶剂名，`solvent_model` 才生效。`None`（未声明）在 QC 层仍表示「继承
  V4 低层溶剂」，V5 的职责是永远显式声明（空串 = 气相），不得让批跑被 V4 配置
  悄悄重新溶剂化。资产 `energy.reference` 由路由派生（`gas` / `cpcm(acetone)` /
  `implicit(<solvent>)`），不得在 stage 代码里硬编码。
- **TS 初猜不是扫描最高能量帧**：`peb_scan` 之后由
  `rph_core/v5/planning/ts_seed.py` 复用 V4 的选择器
  （`rph_core.steps.step2_retro.path_selector`，算法标识
  `endpoint_knee_shift_midpoint_v1`）在拓扑有效帧上做 knee 锚定、按 knee→端点
  跨度比例的右移取帧；参数来自 `v5.planning.select`（缺省键回落
  `SelectionPolicy` 默认值）。选取失败必须带 reason 回落最高能量帧，并在资产
  `evidence.ts_seed` 里写清 `selection_mode`、`ts_seed_frame_index`、
  `scan_peak_index`、`knee_frame_index`、`right_shift_A` 与 `rejection_reason`。
  V5 的扫描是 reactant→product、且几何在**步骤复合物**下标空间（双分子步骤必须
  把两个反应物一起嵌入），所以拓扑参考是扫描起点几何而不是产物几何。
- **L3 的 TS 初猜默认改为产物驱动逆向 SE-GSM（PEB 保留为回退）**：
  `v5.levels.L3.edge_jobs: [path_scan]` 规划 `path_scan`，执行器经
  `qc_jobs.run_gsm_search` → `rph_core/utils/gsm_interface.py` 运行
  pyGSM/GFN2-xTB（闭壳层单重态）并从产物端 `BREAK`/`ADD` 驱动。预算来自新增的
  `v5.pathway`（`num_nodes`、`max_gsm_iters`、`max_opt_steps`、`timeout_seconds`、
  `fallback: peb`），在 profile 构建时并入 `jobs.path_scan.parameters`，因此
  改预算会改 job_key；`jobs.peb_scan` 被复制为 `parameters.peb_fallback`，回退参数
  同样进入 job_key。产物多重度≠1、自由基、多片段、缺少几何驱动或原子序不匹配时，
  记录 `gsm_unsupported_spin` / 具体 reason 后走 PEB，**不得**写成 "GSM failed"；
  返回的 `TSnode_0.xyz` 只是候选（`validated_ts: false`，`candidate_only: true`），
  必须再由 OptTS/Freq 验证。
  可执行文件由 `executables.gsm` / `GSM_PATH` / PATH 解析；缺失是
  `gsm_unavailable` 并走回退，回退资产记 `engine_actual: peb`，运行摘要报
  `path_search.fallbacks`，`rph-c plan` 在 pyGSM 不可解析时给出警告。pyGSM 的
  string growth / 节点优化是串行的，节点 xTB 计算的线程数按 job 申请的核心数解析：
  `v5.pathway.gsm.threads: 0` → `resources.cores_per_worker`（LSF `-n 10` 时为 10），
  同时写入 `OMP_NUM_THREADS` 与 `-nproc`；`mp_cores` 是独立的坐标基 multiprocessing
  池，保持 1。整条边
  （反应物与产物）都必须是闭壳层；回退 PEB 使用产物侧 charge/multiplicity。
  装好 pyGSM 后可用 `rph-c plan --recompute search` 只重键路径边及其 TS 链。
  **层级默认**：L3 默认走 `path_scan`；**L2 默认仍为 `peb_scan`**，需要时在
  per-row `run_config.yaml` 里加 `v5.levels.L2.edge_jobs: [path_scan]` 显式启用。
  **兼容性**：旧 per-row `run_config.yaml` 没有 `edge_jobs` 键，重规划仍生成原来的
  `peb_scan`（L3/L2 都回落代码默认；job-key 版本漂移是旧 runtime 的既有差异，
  不要重规划运行中的行）；`edge_jobs: [peb_scan]` 显式回到旧协议，
  `edge_jobs: []` 表示不规划边种子（继承上层 TS，V5.1 §7.2）。
- **OptTS 默认使用初始 Hessian**：`v5.levels.L3.jobs.ts_opt` 与
  `v5.levels.L2.jobs.ts_opt` 默认 `initial_hessian: calculate`，执行器经
  `QCJobSpec.initial_hessian` 渲染为 ORCA `%geom Calc_Hess true`。该值原先在
  `_execute_ts_opt` 里硬编码，现在改为配置权威并计入 job_key（改动重键 OptTS
  及其依赖，不动参考作业）；没有该键的旧计划在 TS 作业上保留历史 Calc_Hess
  回退，显式 `initial_hessian: model` 可以关闭。2026-12 的复跑显示：批次里失败
  的尝试**本来就带 `Calc_Hess`**，失败瓶颈在初猜；pyGSM / 上层 TS 几何配合
  Hessian 才收敛到单虚频，同一初猜不加 Hessian 会停在极小点或部分收敛。
  L1 保持 model Hessian（DFT 初始 Hessian 成本高且不在批次内），需要时显式设置。
- **逆向 SE-GSM 种子被判定不合法时，改用 PEB 峰 + calc_all 重试**：
  `v5.planning.ts_retry.on_invalid_path_seed: true` 时，若 `ts_opt` 的依赖种子来自
  `path_scan` 且未通过鞍点门（恰好一个虚频、非软模式、能垒高于反应物），执行器
  按该层的 `jobs.peb_scan` 规格现场扫一条 PEB，取能量最高点作初猜，再跑一次
  OptTS：`initial_hessian: calculate`、`recalc_hessian: 1`（ORCA
  `%geom Calc_Hess true` + `Recalc_Hess 1`，即 calc_all）、`max_cycles: 100`
  （`%geom MaxIter 100`）。同时带阻尼参数：`step: prfo`、`trust: -0.1`
  （固定 trust 半径）、`max_step: 0.1`、`hess_min_ev: 0.01`（P-RFO 软模式
  本征值下限）。ORCA 6.1.1 没有 GDIIS 关键字（`Step` 只接受 qn/rfo/prfo）；
  `Trust`/`MaxStep` 在步长已小于它们时不生效，真正压住 row_052 软模式步长
  （0.0066 au）的是 `HESS_MinEV`。该配置下 row_052 PEB 重试 23 步收敛
  （`HURRAY`，梯度超收敛 + 位移合理），1 虚频 −332.31 cm⁻¹，能量
  −81.2702607 Ha。若 path 种子本身已是 PEB 回退则跳过该重试；没有 `ts_retry`
  块的旧配置保持原「帧扫描 → prior-TS」链。重试记录在
  `ts_seed_fallback.policy = "gsm_invalid_peb_calcall"`。

### 3.3 F：特征 parquet

三张 **长表**，列见 `rph_core/v5/contracts.py` 的
`SPECIES_FEATURE_COLUMNS / PATH_FEATURE_COLUMNS / PAIR_FEATURE_COLUMNS`。
每行 = 一个（entity, feature）值：

- `status`：`ok` | `missing`；`missing` 必须带 `reason`（如 `no_asset`、
  `zero_valid_conformers`、`no_competition_path`、`geometry_inconsistent`）。
- `source_asset_ids`：JSON 数组字符串或 list；`value` 为 NaN/None 当且仅当 missing。
- `feature_version`：语义化版本字符串（如 `f1.1.0`），`profile_id` 来自资产。
- F1 电子结构：HOMO/LUMO（hartree）、反应中心电荷（e）、键级；固定原子身份/
  方法/单位/自旋通道；Hirshfeld/Mayer 仅在资产含对应输出时可用，否则 missing。
- F2 构象系综：相对电子能（kcal/mol）、中心距离/夹角分布、命中比例
  `n_hit/n_valid`（无有效构象时两者均 missing；有构象但零命中时比例 0、
  预组织能 missing）、最低命中构象相对最低构象能量。几何规则**版本化为
  `geomrule.2`**：`forming_distance_min_angstrom = 1.75`（短于共价键的接触是既有
  键、不算「正在形成」，因此产物侧的命中比例天然为 0）；成键对不共享原子时，夹角
  取虚拟共享中心处的角，即 `180 − angle(v1, v2)` ∈ [0°, 180°]，对「交换一对
  原子的 a/b」不变（`geomrule.1` 用的是带方向的向量夹角，换序即变成 180−θ）。
- F3 路径：ΔE‡、反应能、TS 成键距离/异步性、模式与端点证据，按
  `read_refinement_manifest()` 校验 schema/几何哈希/理论等级/两端身份。
- F4 竞争：固定 A/B 顺序 `ΔX_AB = X_A − X_B`，同参考/单位/方法；交换 A/B 变号；
  缺副路径输出带 reason 的 missing。

**F 的公开 API**（`rph_features/api.py`）：

```python
def extract_features(graph: Mapping[str, Any], asset_index: Mapping[str, Any],
                     feature_specs: Mapping[str, Any] | None = None,
                     *, work_dir: Path | None = None) -> dict   # FeatureBundle(dict):
    # {"schema_version": "features.v1", "feature_version": "f1.1.0",
    #  "profile_id": ..., "tables": {"species": df, "path": df, "pair": df},
    #  "missing_summary": {...}, "qc_calls": 0}
def write_feature_bundle(bundle: Mapping[str, Any], out_dir: Path) -> dict  # 写 3 parquet + features.v1.json
def read_feature_bundle(out_dir: Path) -> dict
def default_feature_specs() -> dict
```

`extract_features` 只读文件，重提取时 QC 调用次数必须为 0；不写实验温度下的
布居、Gibbs 修正或测量值。

### 3.4 T：观测/折/OOF/覆盖

- `observations.parquet`：列见 `OBSERVATION_COLUMNS`。每个原始行至少一条观测：
  - 每个产率测量一条（`product_id` 绑定产物行；`#2`/`#31` 两产物行分列）；
  - `n.r.` → `value_kind="non_reported"`、`value=0`？**不**：保留原始文本，
    `value=None`，`value_kind="non_reported"`，`inclusion_reason` 说明；
  - `n.d.` → `not_determined`；`<10%` → `upper_bound` 且 `upper=10`；
    `54%（2 steps）` → `two_step_total`；空 → `missing`；
  - 普通数值 `0.41` → `point`、`value=41`、`units="percent"`；
  - dr：#25–28 解析为 `dr_kind`/`dr_value`（`point|lower_bound|upper_bound`，
    `1:1→0`、`12:88→ln(12/88)` 的选择性值由 fit 阶段派生，不在此列硬编码）。
- `fold_assignments.parquet`：按 `group_id`（核准活性底物身份；双组分保留组合）
  冻结外层折；同一实验的全部产物/路径同折；重复条件同折；inner folds 只在
  train 内按底物分组。
- `oof_predictions.parquet`：逐观测、逐模型（B0–B3、选择性模型）OOF 预测。
- `coverage.v1.json`：来源覆盖（已登记原始行/总行）、机理完成（证据齐全路径/
  拟研究路径）、未定项、训练观测数/底物数/文献数/覆盖率。
- 训练：B0 均值、B1 条件 Ridge、B2 本征 Ridge、B3 本征 Ridge + 条件残差；
  所有预处理只在训练折拟合；指标：百分点 MAE、底物宏平均 MAE、逐组残差；
  消融 F1 / F1+F2 / +F3 / +F4 固定同一折。
- 禁止把来源/实验编号/QC 成败/筛选决策作为特征。

**T 的公开 API**（`rph_ml/api.py`）：

```python
def import_workbook(workbook: Path, out_dir: Path, *,
                    sheet: str = "Sheet1", header_row: int = 2,
                    column_map: Mapping[str, Any] | None = None) -> dict
    # 返回 {"observations": df, "coverage": {}, "source": {"sha256":..., "bytes":..., "rows":...}}
def fit_models(observations: Mapping[str, Any], features: Mapping[str, Any], out_dir: Path,
               *, target: str = "yield", models: Sequence[str] = ("B0","B1","B2","B3"),
               folds: Mapping[str, Any] | None = None) -> dict
def evaluate(...) -> dict
def coverage_report(observations, graph | None, out_dir: Path) -> dict
```

`import-workbook` 同时输出 `structure_candidates.v1.json`（供 P 消费，只含
source_row_id/experiment_id/substrate_smiles/product_smiles/doi）。

### 3.5 CLI 契约

```text
rph-p compile --candidates <structure_candidates.v1.json> --edits <approved_edits.v1.json> \
              --template "[3+2]" --out <dir> [--json]
rph-c plan    --graph <reaction_graph.v1.json> --level L2 --out <dir> [--json]
rph-c run     --graph <file> --obligations <obligations.json> --out <dir> \
              [--dry-run] [--resume] [--resources <json>] [--json]
rph-c cleanup --run <dir> [--json]
rph-f extract --graph <file> --assets <qc_asset.v1.json> --out <dir> [--json]
rph-t import-workbook --workbook <xlsx> --out <dir> [--json]
rph-t fit     --observations <parquet> --features <dir> --out <dir> [--target yield] [--json]
rph-t evaluate --observations <parquet> --features <dir> --out <dir> [--json]
rph-t coverage --observations <parquet> --graph <graph.json> --out <dir> [--json]
```

- 每个命令显式传入上一模块的版本化文件/协议/输出目录；`--json` 打印机器可读
  摘要到 stdout，人类摘要写日志/stderr。
- `rph-c cleanup --run <dir>` 按同一套存储策略清理一个已完成 run 的临时文件
  （per-seed `gfnff/conf_*`、GFN2 `opt/conf_*`、ORCA `*.gbw`/`*.densities`），
  不动资产、manifest、输入/输出 `.xyz`/`.out`；失败 job 的 scratch 保留用于诊断。
  新 run 在 runner 里每个 job 成功落资产后自动执行同样的清理。
- 退出码：0 成功、2 契约/输入错误、3 部分失败（如若干 obligation failed）。
- `bin/rph-p`、`bin/rph-c`、`bin/rph-f`、`bin/rph-t` 是薄壳（加 `sys.path` 后调
  `python -m rph_core.v5.mechanism.cli` 等模块）。

---

## 4. 测试与验收（每个模块必须自带）

- 全部测试用**合成数据**；不依赖真实工作簿；不联网；单测 < 30 s。
- P：`compile_graph` 合成 nitrone 用例；`#3` 型单边、`#31` 型双产物、`#24–28`
  型双反应物、`#33/#34` 型净变化分层；公式不守恒清单；哈希对标签/来源备注稳定；
  `resolve_peb_forming_bonds` 在生成 PEB 输入前被调用（可用 monkeypatch 断言）。
- C：obligation 数量/依赖/确定性；dry-run 资产与 SQLite 幂等（同 job_key 不重复）；
  resume 复用；故障隔离（一个失败不影响其他）；证据校验（0 虚频/TS 1 虚频/IRC
  端点/相对路径）；V5 profile 方法字段与 `config/defaults.yaml` 一致。
- F：三张表列契约；missing 语义（无构象/零命中/缺副路径）；重提取 QC 调用 0；
  单位与来源资产；F4 交换 A/B 变号。
- T：导入合成工作簿（含合并单元格/`<10%`/`n.r.`/`n.d.`/两步/0.41/dr）；标签分类；
  分组折无泄漏；B0–B3 在同一折上比较；OOF 行数与观测一致；选择性符号；覆盖率
  分母正确。
- V4：计划 §8 的 5 个测试文件全部通过（59/59），不得改 V4 生产行为。

M0 集成（lead 负责）：用合成夹具跑通
`import-workbook → compile → plan → run(dry) → extract → fit/coverage`，
断言四方使用同一 `graph_id`/`species_id`/`pathway_id`/`profile_id`/单位/schema 版本，
且 `qc_calls == 0`、`resume` 不重复计算。

## 5. 提交与汇报

- 不要自行 `git commit`/`git push`；完成实现与测试后停下，由 lead 统一审查提交。
- 汇报格式：改了哪些文件、跑过的命令与结果（pytest 摘要）、未完成/风险点、
  需要 lead 决策的问题（≤5 条）。

## 6. 实现期决策记录（2026-11-30，实现完成后回填）

以下是开发过程中为打通 M0 集成而固定的细节，均已由代码与测试锁定；后续修改
交换格式时应同步更新本节。

**P（反应图）**
- `graph["provenance"]` / `graph["source"]` 放在**顶层**，不嵌入每个 species/pathway，
  这样 `contracts.content_hash` 只排除顶层键即可保证“改标签/来源备注不变哈希”。
- `steps[].bond_edits` 两种写法：显式给出时 `a/b` 为 **atom-map 号（1-based，跨
  species 共享同一 map 空间）**；省略时由 reactants/products 的 `mapped_smiles`
  atom-map 差异自动推导（`[3+2]` 模板校验恰好两条 `form`，允许并记录
  `change_order`）。`a_xyz_idx` 留空，由 C 经 `resolve_peb_forming_bonds` 绑定。
- 保留编辑声明的 `species_id`，跨行相同化学结构**不去重**（C/F 用
  `identity_hash` 做化学身份判断）。
- 所有来源行都无法编译出守恒边时 `compile_graph` 抛 `ContractError`；只要有一
  条可编译边就返回图，其余行进 `review.unresolved`/`divergent_pairs`。

**C（规划/执行）**
- TS 作业按 **step 绑定**：图里 `transition_state_id=null`（S0 常态）时，plan
  生成 `role="ts"`、`species_id=null`、`step_id` 有值的 ts_opt / TS frequency /
  双向 IRC / 同几何 bridge SP 义务；资产 evidence 必须带
  `frequencies_cm1`（TS 恰 1 个负值）、`ts_mode_valid`、`irc_endpoints`
  （forward/reverse species id + `endpoint_ok`/`identity_ok`）、结构化
  `homo_hartree/lumo_hartree/charges/charge_model/bond_orders/
  reaction_center_atoms/forming_distances_angstrom`；`forming_bonds` **只在几何下标
  空间已解析**（每条选中 edit 的 `a_xyz_idx/b_xyz_idx` 都存在）时才写，未解析时写
  `forming_map_pairs`（映射号空间）并记录 `reaction_center_bonds_index_space`——
  atom-map 号永远不得冒充几何下标，越界下标 drop-and-report 而不是取模回绕。并写最小
  `refinement_manifest.v1`（`evidence.refinement_manifest` 指相对路径，geometry
  哈希与资产一致）。
- dry-run 能量：`原子数 × 每原子基准（约 -37.5 hartree，由图 content_hash 稳定
  派生）+ role 偏移（TS +0.05、INT +0.02、product -0.02、其余微抖动）`，同一
  job_key 逐字节稳定；保证 F3 的 ΔE‡/ΔE 落在 ±100 kcal/mol 内。
- `run_pending` 的 dry-run 产出 `assets/` 目录、`qc_asset.v1.json`、
  `run_manifest.v1.json`、`job_state.sqlite`；resume 只补 pending/failed，
  已完成 job_key 不重算、不重复入账。

**F（特征）**
- 数据源以 `qc_asset.v1.json` 的结构化字段为主；原始 QC 文件解析是可选的，
  文件缺失/不可解析只影响对应特征（missing+reason），不触发 QC、不使整表失败。
- F3 在 graph 无 TS species 时回退到 **step 级 TS 资产**（`step_id` 匹配、
  `role="ts"`），要求 TS 与 reactants 的 method/level/reference/profile 一致，
  否则 `missing/energy_reference_mismatch`；缺 manifest 时若结构化证据齐全
  （恰 1 负频）可判 `evidence_ok`，manifest 状态单独记录。
- 多步路径级 ΔE‡ = 各步 ΔE‡ **求和**（`aggregation=sum_of_step_barriers`）。
- F4 竞争对按**反应物化学身份**（`identity_hash` → InChIKey → canonical
  SMILES）配对，A=main pathway，B=竞争 pathway；要求产物身份不同；识别不到
  输出 `missing/no_competition_path`。

**T（导入/训练）**
- `source_row_id` 采用 Excel 行号（表头第 2 行 → 数据 3–52 行，`row_003`…），
  合并单元格按声明展开并保留锚点；`import-workbook` 同时产出
  `structure_candidates.v1.json`（只含 source_row_id/experiment_id/底物/产物/DOI）。
- `fit_models` 按 `observations.pathway_id/product_id/substrate_id ↔ features`
  的 `entity_id`（pair 表另用 `pathway_a`/`pathway_b`）连接；连接不到不报错，
  B2/B3 记 missing 并写 `missing_reasons`；`oof_predictions.parquet` 另含
  `SEL_B0` 选择性行（`y_kind=selectivity_ln`），统计时可训练行数时按 model_id
  过滤。

