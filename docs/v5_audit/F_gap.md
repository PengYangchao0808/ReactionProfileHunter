# V5 §6 Agent F（独立本征特征）· 原料与缺口审计

> 审计对象：`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md` §6（第 91–102 行）
> 基线：ReactionProfileHunter `v4.0.1-1-g8aca5cc`（工作树脏：`config/defaults.yaml`、两个 test 文件有未提交改动）
> 方式：只读源码 + 只读磁盘产物。未修改任何源码，未运行任何 QC，未提交。
> 审计日期：2026-12-01

---

## 0. 结论摘要（先看这四条）

1. **外部包确认不存在。** `/home/xieningke` 下无 `RPH_Postprocess` / `rph_features` / `rph_ml` 目录（深度 3 的递归查找 0 命中）；`.venv/bin/pip list` 65 个包里没有任何 `rph*` 包，也没有 `rph_schemas`。§6「外部源码未核实」成立，且比预期更彻底：**连 pip 层面都没有痕迹**。

2. **F 线的交接契约已经写好了，而且写得很细——这是本次审计最重要的发现。** `docs/V4_ML_CONTRACT.md`（470 行）不是一份泛泛的约定书，它逐阶段列出了 manifest 字段路径、34 列基线特征名与单位、`FeatureSpec` dataclass 定义、四级 `missing_reason` 枚举、`schema_signature` 算法、`nan_policy` 执行语义，甚至给出了 `rph_features` 的 8 个模块名（`conformer.py` / `thermo.py` / `geometry.py` / `frequency.py` / `ts_mode.py` / `intermediate.py` / `reaction_aggregate.py` / `orbital.py`）。**新写量因此显著小于 §6 的悲观暗示。**

3. **但契约的表形状与 V5 §3/§6 不一致，且 F1 的原料是「代码在、管线不产」。**
   - 表形状：V4 契约是**宽表**（34 列 `features_raw` / 29 列可部署，`layout_contract.py:49` 里还留着 `features_raw.csv` 这个文件名），V5 §3/§6 要的是**长表 parquet**（`entity_id / feature_version / profile_id / feature_id / value / unit / status / source_asset_ids`）。语义可复用，表结构必须重写。
   - F1 原料：`charge_reader.py`（189 行，NBO/CM5/Mulliken）与 `fchk_reader.py`（468 行）、`multiwfn_runner.py`（669 行）在 V4 里**全部是零调用者的孤儿代码**，而且都是 **Gaussian 系格式**（`.fchk` / `.wfn` / `.wfx`），V4 只跑 ORCA。更关键：`orca_input_renderer.py:69` 把 `nopop miniprint` 硬编码进**每一条** ORCA 路由。

4. **实测确认：电荷数据当前一个字节都没有。** 磁盘上现成的 181 个 ORCA 输入全部含 `nopop`；362 个 `.out` 里 **0 个**有 `MULLIKEN ATOMIC` / `LOEWDIN ATOMIC`；但 **181 个**有 `ORBITAL ENERGIES` 块，**181 个** `.gbw` 波函数文件仍在盘上。→ HOMO/LUMO 现在就能零重算解析；电荷/键级必须走 `.gbw → orca_2mkl → molden → Multiwfn`，而 RPH 侧没有任何 2mkl 调用。

**量级：`rph_features` 新增 2.5k–3.8k 行源码（含测试 3.4k–5.2k），乐观 18 人日 / 悲观 40 人日，置信度中。**

---

## 1. 外部包存在性复核（任务前置项）

| 检查项 | 命令 | 结果 |
|---|---|---|
| `/home/xieningke/RPH_Postprocess` | `ls -d` | 不存在（`没有那个文件或目录`） |
| `/home/xieningke/rph_features` | `ls -d` | 不存在 |
| `/home/xieningke/rph_ml` | `ls -d` | 不存在 |
| 全盘深度 3 递归 | `find /home/xieningke -maxdepth 3 -name ...` | 0 命中 |
| pip 已安装包 | `.venv/bin/pip list`（65 包） | 无任何 `rph*`；最接近的是 `chemex-lit`（editable，指向 `/home/xieningke/ChemEX/Chemex`，与本线无关） |
| `RPH_Test_Results`（契约 §8 引用的 golden 根） | `ls -d` | **不存在** |
| `scripts/audit/`（契约 D3 引用的 `train_v15_v4s3.py`） | `ls` | **不存在** |

→ §6「已有外部实现取得后可按相同契约接入」这句是**唯一正确的接口假设**，但「按相同契约」需要改为「按相同*语义*、新表结构」，理由见 §3。

---

## 2. 现成可用的原料

### 2.1 电子结构（F1）

| 文件:行 | 提供什么 | 状态判定 |
|---|---|---|
| `rph_core/utils/charge_reader.py:20` | `ChargeReader` 类，`read_charges()` 按优先级回退 | ⚠️ 孤儿代码 |
| `:29` | 默认优先级 `['NBO','CM5','MULLIKEN']`（可由 config 覆盖） | 可复用逻辑 |
| `:64` `_read_nbo` | 用**正则**从 NBO 输出抓 `Summary of Natural Population Analysis` 段，失败后退化为"逐行抓最后一个 float" | ⚠️ 脆弱：正则 `([\d\s.\-+]+)` 会跨行吞掉表头；退化分支会把非电荷列（如 occupancy）当电荷 |
| `:119` `_read_cm5_from_fchk` | 委托 `FCHKReader.get_charges('CM5')` | ⚠️ 仅 Gaussian `.fchk` |
| `:144` `_read_mulliken_from_fchk` | 委托 `FCHKReader.get_charges('MULLIKEN')` | ⚠️ 仅 Gaussian `.fchk` |
| `rph_core/utils/fchk_reader.py:41` | `FCHKReader`：Fortran 浮点（`D`/`E` 指数）解析、数组块、电子数、原子序数 | ✅ 质量不错，可直接复用 |
| `:259` / `:280` | `_extract_mulliken_charges` / `_extract_cm5_charges` | 仅 `fchk` key |
| `:329` `get_homo_lumo` | HOMO/LUMO（eV），已处理 R/UHF | ✅ 逻辑可移植到 ORCA |
| `:365` `get_cdft_indices` | 化学势 μ=(H+L)/2、硬度 η=L−H | ✅ |
| `:394` `get_charges` | `MULLIKEN` / `CM5` 两路 | ✅ |
| `rph_core/utils/multiwfn_runner.py:37` | `MultiwfnResult`：Fukui f+/f−/f0、dual descriptor、QTAIM BCP (ρ, ∇²ρ)、NCI 统计 | ⚠️ 孤儿代码 |
| `:345` / `:406` / `:468` / `:528` | Fukui / 双描述符 / QTAIM BCP / `run_complete_analysis` | 有缓存、fail-open、warning code，工程质量尚可 |
| `:609` `run_multiwfn_feature_extraction` | **唯一现成的"特征字典"出口**：`mw_*` 前缀 + `mw_status` + `mw_missing_reason` | 🔶 这是 V4 里最接近 F 线"特征产出"的代码，但只在 V3 语境下语义完整 |
| `:97` `:354` | 输入只接受 `.fchk` / `.wfn` / `.wfx` | ❌ **不接受 `.molden`，不接受 `.gbw`** |

**Hirshfeld / Mayer：全库 0 命中。** `grep -rn 'hirshfeld|Hirshfeld|mayer|Mayer|bond_order' rph_core/` 只命中 `semantic_slicer.py` 里两行注释（"No bond order dependence"）。→ §6 说「Hirshfeld 和 Mayer 要核对 C 的输出并补解析」——实际情况比"补解析"更重：**没有任何解析骨架，也没有产出源**。

**xTB 电荷 / Wiberg 走哪条路：走不通。** `xtb_runner.py` 与 `steps/conformer_search/xtb_thermo.py` 里 `charge` 只作为 `--chrg` 入参出现（`xtb_runner.py:266,381,539,905`）；没有任何代码解析 xTB 的 Mulliken/CM5/Wiberg 输出。xTB 的 `--pop` / `wbo` 产物**从未被请求，也从未被读取**。

**ORCA 侧实测（决定性）**

```
orca_input_renderer.py:69 →  parts.extend(["noautostart", "miniprint", "nopop"])
```

- `Output/_smoke_s1` 下 **181** 个 `.inp`，**181/181 含 `nopop`**。
- 对应 **362** 个 `.out`：`MULLIKEN ATOMIC` / `LOEWDIN ATOMIC` 命中 **0**；`ORBITAL ENERGIES` 命中 **181**。
- `.gbw` 文件 **181** 个，全部在盘上（ORCA 默认写，RPH 不删）。
- 抽查 `Output/_smoke_s1/S1_ConfSearch/precursor/ranking/conf_0001/conf_0001_2b3478c5.out:575` 起的 `ORBITAL ENERGIES` 块：`NO / OCC / E(Eh) / E(eV)` 四列齐全 → **HOMO/LUMO、gap、轨道能谱零重算可得**。
- 同目录另有 `.property.txt`（ORCA 6 JSON-ish 属性文件）：含 `$SCF_Dipole_Moment`、`$Calculation_Info`（Charge/Mult/NumOfAtoms/NumOfBasisFuncts）、`$DFT_Energy`、`$Solvation_Details`。**但无电荷、无键级**。

→ F1 现实分解：**HOMO/LUMO ✅ 免费；反应中心电荷 ❌ 需重算或改路由；键级 ❌ 同上**。

### 2.2 几何 / 构象（F2）

| 文件:行 | 提供什么 |
|---|---|
| `rph_core/steps/conformer_search/ensemble_thermo.py:29` `calculate_ensemble_thermodynamics` | 配分函数、Boltzmann 布居、`G_conf_rel = -RT ln Z_rel`、简并度校验（拒绝 bool/非整数/非法 T）。95 行，纯函数、无 IO，**可直接搬进 F** |
| `rph_core/steps/conformer_search/deduplicator.py:41` `TorsionAwareDeduplicator` | 扭转签名等价 + heavy-atom RMSD 预筛 + 合并溯源（`merged_from` / `merge_count`） |
| `rph_core/steps/conformer_search/torsion_signature.py`（130 行） | 规范化扭转签名构造与等价判定 |
| `rph_core/utils/geometry_tools.py:22` `GeometryUtils` | `calculate_distance` / `calculate_angle` / `calculate_dihedral` / `get_center_of_mass` / `rotate_coords` / `translate_coords` / `calculate_rmsd` |
| `:296` `kabsch_rmsd` | Kabsch 对齐 RMSD |
| `:332` `BondOperations` / `:340` `stretch_bond` | 键伸缩（TS 初猜与端点验证用） |
| `:382` `CoordinateExtractor` / `:569` `LogParser` | 从 ORCA/Gaussian 输出反提几何、`get_charge_spin_from_orca_out`、`extract_last_converged_coords` |
| `rph_core/utils/file_io.py:33` `read_xyz` | 带 `(path, mtime_ns, size)` 键的 `lru_cache` XYZ 解析（C 加速已由 numpy 承担） |

**S1 manifest 的落盘统计（实测，`Output/_smoke_s1/S1_ConfSearch/product_major/manifest.json`）**

- 构象相对能：`candidates[i].relative_free_energy_kcal`、`relative_s1_score_kcal`、`relative_energy_kcal`、`s1_score_hartree`、`boltzmann_population`、`relative_partition_weight` ✅
- 去重统计：`candidates[i].merged_from` / `merge_count` / `degeneracy` / `degeneracy_source`；`pipeline_log` 里 `{"step":"torsion_dedup","candidates":6}` ✅
- 失败统计：`pipeline_log` 的 `{"step":"b97_sp","candidates":6,"failed":0}`；`ensemble_thermodynamics.failed_conformer_ids: []`、`incomplete_reasons: []` ✅
- 方法标注：`candidates[i].b973c_electronic_model = "B97-3c/CPCM(acetone)"`、`xtb_mrrho_solvent_model = "ALPB(acetone)"`、`xtb_mrrho_gfn_level = 2` ✅（**方法字符串是冻结在候选级字段里的，F 不用回推**）
- 温度：`ensemble_thermodynamics.temperature_k = 298.15` ✅
- **几何哈希：❌ 候选级没有**。只有 `provenance.extra.selected_xyz_hash`（一个分子一个）。候选只有相对路径 `xyz: "product_major/candidates/conf_0001.xyz"`。
- **几何规则命中率（`n_hit/n_valid`、预组织能）：❌ 完全没有**。S1 里没有任何"中心距离/夹角规则"判定的概念。

→ F2 的三个量（相对能、去重、失败统计）**已落盘且好读**；`n_hit/n_valid` 与"最低命中构象相对最低构象能量"必须是 F 新写的规则层。

### 2.3 路径能量（F3）

| 文件:行 | 提供什么 |
|---|---|
| `rph_core/steps/refinement/manifest_io.py:52` `read_refinement_manifest` | 读 JSON；按 `schema_version` 分派：`refinement_manifest_v1` 直通、`s3_low_level_v3` / `s4_high_level_v4` 走适配器；未知 schema **警告后原样返回**（不抛错） |
| `:87` / `:102` | legacy 适配：补 `stage` / `fidelity` / `profile_id`（加 `_legacy` 后缀）；dict 形态 `structures` 转 list |
| `:113` | `__all__` 只导出这 4 个符号 |
| `rph_core/v4_orchestrator.py:1156` | **全库唯一消费点**：S3→S4 交接，把 `structures[]` 投影成 S4 的 `StructureRequest` 字段（可作 F 读取器的写法样板） |

**`read_refinement_manifest` 实际**不做**什么**（这是 §6 的措辞与实现之间的最大落差）：

- ❌ 不校验 `geometry_hash` / `canonical_xyz` 是否一致（119 行内无任何 `sha256` 比对）
- ❌ 不校验理论等级（`profile_id` 只做 `setdefault` 兜底，不与 `config/defaults.yaml` 的理论段对账）
- ❌ 不校验端点化学身份（不读 `forming_bonds` 跨结构的一致性）
- ❌ 不校验 `ml_usability` 与原始 `*_status` 是否自洽

§6 写的"以 `read_refinement_manifest` 读取**并校验** schema、几何哈希、理论等级及两端化学身份"——**读取有，校验要 F 自己写。**

**F3 所需量在 S3/S4 `structures[i]` 里的落点**（`engine.py:3500` `_build_structure_payload`，逐字段核过）：

| F3 需要 | manifest 字段 | 行 | 判定 |
|---|---|---|---|
| ΔE‡ | `sp_energy_hartree` :3575 + `thermochemistry.gibbs_free_energy_hartree` :3577 | 3500ff | ✅ 但要 F 自己按端点做差、按 `forming_bonds` 归边 |
| 反应能 | 同上（端点级能量） | | ✅ 计算量在 F |
| TS 成键距离 | `forming_bonds` :3593（**int/ts 记录上有，product/precursor 上是 `[]`**）+ `canonical_xyz` :3555 | | ✅ F 自己测距 |
| 异步性 | 无现成字段 | | 🔶 由两对 `forming_bonds` 距离算，F 新写 |
| 模式证据 | `ts_classification.mode_identity` / `.stationary_point_class` / `.alignment_score` :3548；`canonical_imaginary_frequencies_cm1`；`canonical_hessian_path` | | ✅ 标量齐；**本征矢不落盘**，要 F 读 hessian 重算 |
| 端点证据 | `irc_endpoints` :3585 + `irc_status` | | ⚠️ **只在 `irc_midpoint_recovery` 一条 rescue 支路写**（`engine.py:2605`、`:2642`），常规 TS 验证不产端点身份 |
| 多步能量序列 | `id` / `role` / `kind` / `variant_id` / `branch_id` / `pathway_id` / `parent_structure_id` / `source_stage` | 3509–3593 | ⚠️ 有**分支**级维度，**没有 step 级**（V5 §3 要 `steps[]` 有序序列） |

### 2.4 只读抽取器先例（任务项 5）

`grep -rn --include=*.py -Ei 'pyarrow|to_parquet|import pandas|feature_spec|features_raw|ManifestExtractor'` → **仅 1 命中**：

```
rph_core/utils/layout_contract.py:49   "s4": StepContract("s4", {"features_raw_csv": "features_raw.csv"})
```

即：`features_raw.csv` 只是某个**遗留 layout 检查**里"要求文件存在"的名字，**全库没有任何代码写它**。而且该文件里的 `STEP_DIRS` 是 `S4_Data`，与当前 V4 实际输出 `S4_HighLevel` 不一致（`layout_contract.py:12-18` vs `AGENTS.md` 输出契约）→ 这是一份**已失效的死契约**，不能当接口用。

→ **结论：零个现成的只读抽取器。** 最接近的可抄对象是 `v4_orchestrator.py:1156-1200` 那段"读 manifest → 字段投影 → 按 id 索引"的写法，以及 `multiwfn_runner.py:609` 的"特征字典 + status + missing_reason"模式。

### 2.5 依赖现状（任务项 6）

`requirements.txt`（7 个包）：

```
numpy>=1.20  scipy>=1.7  rdkit>=2021.09  pyyaml>=6.0
matplotlib>=3.5  pytest>=7.0  rich>=13.0
```

`.venv` 实测（Python 3.11.13）：

| 包 | 状态 | 对 F 的意义 |
|---|---|---|
| `numpy` 2.4.6 / `scipy` 1.17.1 | ✅ 有 | 几何、Kabsch、配分函数够用 |
| `rdkit` 2026.3.6 | ✅ 有 | 立体化学规范化、SMILES↔XYZ 映射可复用 |
| `openpyxl` 3.1.5 | ✅ 有 | T 线的 xlsx 读取（不属于 F） |
| **`pandas`** | ❌ **无** | 长表组装要手写或新增 |
| **`pyarrow`** | ❌ **无** | **写 parquet 必须新增依赖** |
| **`sklearn`** | ❌ 无 | 属于 `rph_ml`，不阻塞 F |
| `polars` / `ase` / `openbabel` | ❌ 无 | — |

→ **落地成本的一个硬点：V5 §3 要求 parquet 交换，而 `.venv` 没有 pyarrow。** 三条路：(a) 新增 `pyarrow>=15`（最省事，几 MB 到几十 MB）；(b) 退化 CSV/JSONL 交换（违背 §3 字面要求）；(c) 手写 parquet（不现实）。建议 (a)，但**这是一个需要显式批准的依赖变更**。

---

## 3. `docs/V4_ML_CONTRACT.md` 已覆盖 / 未覆盖

文件 470 行，24 KB。**它不是背景文档，而是一份 90% 完成的 F 线规格书。** 其 §0 的权责表已经把 owner 划到 `RPH_Postprocess/rph_features` 与 `rph_ml`，§5 逐阶段写生成方保证，§6 写双向边界，§7 还留了四条已决策记录（D1–D4）。

### 3.1 已覆盖（可直接当规格用）

| 契约位置 | 内容 | 对 F 的价值 |
|---|---|---|
| §1.1 :33 | 列命名 `<cluster>.<quantity>`；能量差把操作数写进名字（`thermo.dG_ts_int`）；**单位进列名进契约**（`*_kcal`/`*_hartree`/`*_angstrom`/`*_cm1`），换算只做一次 | **F 的 `unit` 字段定义现成** |
| §1.2 :48 | 34 列基线 + 29 列可部署的完整清单（META/FEATURE/LABEL/TARGET 分层与列数） | 特征名与分组现成 |
| §1.3 :73 | C1–C8 扩展集：每簇的模块名、要加几列、数据源（C1 conformer 20 列、C2 thermo 9、C3 geometry 7、C4 freq 4、C5 ts_mode 2、C6 intermediate 3、C7 aggregate 6、C8 orbital 10–20） | **F 的模块切分现成** |
| §1.3 :91 | S1 字段名勘误（`b973c_sp_energy_hartree` 不是 `b97_3c_*`；`ensemble_free_energy_estimate_hartree` 带 `_estimate_`） | 省掉一批踩坑 |
| §2.1 :107 | `FeatureSpec` frozen dataclass 全字段：`column/cluster/unit/physical_meaning/formula/source/missing_reason/nan_policy/layer/backend` | **直接可抄的代码** |
| §2.2 :121 | `declare_features()` + base `run()` 自动三件事（并入 `feature_meta`、进签名哈希、校验 extracted ⊆ declared，多/少列都是硬错） | F 的框架骨架现成 |
| §2.3 :135 | `source` 结构化格式 `<artifact>: <json_path>`，可机器解析 | `source_asset_ids` 的祖先 |
| §3.1 :145 | 四条缺失语义：抽取层恒有列+配对 reason；结构层缺件则**整行 skip** 而非 NaN 填充；`nan_policy` 在组装期**执行**；训练侧禁止隐式零填 | F 最易出错处的现成规矩 |
| §3.2 :154 | `missing_reason` 四值枚举（`MISSING_ARTIFACT`/`MISSING_MANIFEST_ENTRY`/`DEGRADED_FALLBACK`/`NA_STRUCTURE`） | **V5 §6 完全没提，但 F 必须要** |
| §4.1–4.3 :174 | `SCHEMA_VERSION` 单常量；`schema_signature` = sha1(version + specs + columns + plugins)，**只哈希定义不哈希值**；训练侧不匹配则硬停并 diff | F 的 `feature_version` 有了现成算法 |
| §4.5 :212 | 温度双轨：`thermochemistry.temperature_K`（247.55 K，计算基）vs `temperature_c`（实验条件，映射元数据） | 防泄漏的现成红线 |
| §5.1 :230 | S0 字段表（`forming_bonds` / `mapped_forming_bonds` / `atom_mapping_digest` / `canonical_*_smiles`）+ 明写"条件元数据不在 mechanism.json" | ✅ 与实测一致 |
| §5.2 :247 | S1 字段表（candidate 级 6 个能量/布居字段 + `ensemble_thermodynamics` 8 个 + `thermodynamic_rank1` + `selected_xyz`），并标注 `selected`/`representative_candidates` 已废弃 | ✅ 与实测一致 |
| §5.4 :290 | S3 逐簇字段表：Identity/Energy/Geometry/Frequency/TS mode/Intermediate/Usability/Embedded-S1，含 `int_classification.metrics.*` **不是** `int_metrics.*` 的坑、`forming_bonds` 在 product/precursor 上为空、pair 顺序与 S0 可能相反 | **F3 的字段地图现成** |
| §5.6 :392 | 9 个属性的独立门（`geometry`/`electronic_energy`/`enthalpy`/`gibbs_free_energy`/`frequency_descriptors`/`ts_descriptors`/`intermediate_descriptors`/`mechanism_label`/`multifidelity_pair`）及其公式 | **F 的质检门现成** |
| §5.4 :373 | SP 能量回退优先级 `sp_output → sp_gt_rescue → thermo_sp → manifest_sp → none`，低于 `sp_output` 打 `DEGRADED_FALLBACK` | F1/F3 的降级判定现成 |
| §6 :413 | 生成方 5 条保证 + 3 条不保证 + 消费方 4 条保证 | 分工边界的书面依据 |

### 3.2 未覆盖 / 与 V5 §6 的差

| # | 差异 | 影响 | 严重度 |
|---|---|---|---|
| D-1 | **表形状**：契约是宽表（一反应一行、34/29 列）；V5 §3 要长表（`entity_id, feature_id, value, unit, status` 一行一特征）。`entity_id` 与 `feature_id` 的笛卡尔积、稀疏写出、`source_asset_ids` 数组，契约里都没有 | `dataset.py` 与写出层必须重写；`FeatureSpec` 保留但要多一个 `entity_scope ∈ {species, path, pair}` | **高** |
| D-2 | **`asset_id` 不存在**：全库 `grep asset_id` → 0 命中。契约用 `source: "<artifact>: <json_path>"` 代替 | F 要新建 asset 身份层（见 §5 的 `asset_index.py`）。好在 `run_id`（manifest 顶层）+ `structure_id`（:3509）足以派生，**不必改 RPH** | **高** |
| D-3 | **`geometry_sha256` 只在 S3/S4 有**（`geometry_hash` :3556）；S1 候选无、S0 只有 `atom_mapping_digest` | F2 的构象级溯源缺一级；要么 RPH 补，要么 F 现算（F 现算更便宜，见 §7） | 中 |
| D-4 | **`profile_id` 只管 S3/S4**。V5 §3 要求 F 输出带 `profile_id` 且 F4 只在"同 profile"内相减；S1/S2 的 `protocol_id: censo_light_inspired` 与 `scan_profile_schema: s2_scan_profile_v11` 是另一套命名 | F 要建 profile 归一化表；否则 F4 的同参考校验无锚 | 中 |
| D-5 | **无 F2 的"几何规则命中率"概念**。契约 C1 的 20 列全是能量/布居/简并/热化学 | 预组织能、`n_hit/n_valid` 全新（V5 §6 F2 独有） | 中 |
| D-6 | **无 F3 的"多步能量序列"**。契约只有 `pathway_id`，没有有序 `steps[]` | V5 §4 的 `reaction_graph.v1.json` 要由 P 提供；F3 需消费它，属跨线依赖 | 中 |
| D-7 | **无 F4 的有序 A/B 对**。契约 C7 只做 `dE_major_minor` 这类固定 major/minor 差，不保证"交换 A/B 变号" | `f4_pair.py` 全新 | 中 |
| D-8 | **`ml_usability` 门与实现不一致**（详见 §4.3） | F 若照契约写，会读到错的 `ts_descriptors` | 中 |
| D-9 | **§5.3 S2 字段表与代码不符**（详见 §4.2） | 按契约写的 S2 读取器会取到 `None` | 中 |
| D-10 | 契约 §8 的验证命令全部指向不存在的路径（`RPH_Test_Results/...`、`tests/test_v4_s3_compat.py`、`tests/test_rph_ml_contract.py`） | 无法用它做验收；F 的 golden 测试要自建 | 中 |

**合计：契约覆盖了约 70% 的"语义规格"（列名、单位、缺失语义、门、字段路径），0% 的"V5 表结构"，以及 F2 规则层 / F4 对偶 / 多步序列这三块新语义。**

---

## 4. 各阶段 manifest 的实际 schema

### 4.1 S0 `S0_Mechanism/mechanism.json`（实测，`schema_version: s0_mechanism_v3`）

```
schema_version, stage, run_id, source, rx_id, source_csv, source_row_hash,
reaction_type, topology, cyclo_mode, precursor_type,
canonical_product_smiles, canonical_precursor_smiles,
mapped_product_smiles, mapped_precursor_smiles,
forming_bonds=[[2,14],[18,17]], mapped_forming_bonds=[[5,11],[7,8]],
index_base=0, index_space="geometry_product_smiles_idx",
atom_mapping_ref, atom_mapping_digest, mapping_confidence, mapping_trusted,
confidence, variants[], mechanism_graph_ref, branch_plan_ref, provenance{}
```
✅ 条款与契约 §5.1 一致；✅ 无实验条件字段（防泄漏正确）。

### 4.2 S1 `S1_ConfSearch/{variant}/manifest.json`（实测，`s1_censo_light_ranking_v4`）

> 注意路径：**per-variant 目录**（`product_major` / `product_minor_001` / `precursor`），不是根 `AGENTS.md` 写的 `S1_ConfSearch/product/manifest.json`。V4_ML_CONTRACT §5.2 已指出这点，实测确认。

顶层 30 个 key：
`schema_version, stage, run_id, protocol_id, protocol{}, molecule, ranking_formula, scoring_mode, thermochemistry_status, final_window_kcal, pipeline_log[], scheduling_summary{}, ensemble_thermodynamics{20 keys}, candidates[6], thermodynamic_rank1, reactivity_screening_candidates[], provisional_geometry_selection, selection_basis, representative_candidates[] (deprecated), selected (deprecated), selected_xyz, atom_mapping_ref, atom_mapping_status, deprecated_fields[], provenance{}`

候选级 46 个 key（节选与 F 相关的）：
`id, xyz, source_conformer_id, merged_from[], merge_count, degeneracy, degeneracy_source, status, torsion_signature, source, relative_energy_kcal, relative_s1_score_kcal, relative_free_energy_kcal, relative_partition_weight, boltzmann_population, s1_score_hartree, b973c_sp_energy_hartree, g_rrho_correction_hartree, xtb_energy_hartree, xtb_total_free_energy_alpb_hartree, xtb_mrrho_thermal_correction_hartree, xtb_mrrho_solvent_model, xtb_mrrho_gfn_level, b973c_electronic_cpcm_hartree, b973c_electronic_model, sp_status, mrrho_status, thermochemistry_usable, sp_output, sp_wall_seconds, sp_scf_cycles, sp_nprocs, sp_maxcore_mb_per_rank`

`ensemble_thermodynamics`：`status, temperature_k=298.15, ensemble_member_count, partition_function_relative, conformational_free_energy_correction_kcal, reference_free_energy_hartree, ensemble_free_energy_estimate_hartree, population_sum, failed_conformer_ids[], incomplete_reasons[], required_downstream_action, reference_conformer_id, reference_g_rrho_correction_hartree, ensemble_thermochemistry_correction_hartree, thermochemistry_status, thermochemistry_complete, free_energy_formula, ensemble_formula, partition_formula, conformational_correction_formula`

`pipeline_log`（进程内漏斗，**这就是"失败统计已落盘"的实证**）：
```json
[{"step":"crest","candidates":6},{"step":"energy_parse","candidates":6},
 {"step":"torsion_dedup","candidates":6},{"step":"b97_sp","candidates":6,"failed":0},
 {"step":"mrrho","candidates":6,"scoring_mode":"b97_3c_plus_mrrho","thermochemistry_status":"complete"},
 {"step":"representative_selection","ensemble_candidates":6,"representatives":4}]
```

### 4.3 S2 `S2_PEB/{variant}/manifest.json`（读码，`s2_peb_manifest_v11`，`v4_orchestrator.py:2148` `_write_s2`）

```
schema_version, stage, run_id, method, peb_peak, intermediate_xyz, forming_bonds,
mapping_status, scan_profile, scan_plot, ts_guess_index, ts_energy_peak_index,
ts_seed_index, ts_seed_reactant_backoff_A, ts_selection_method,
ts_selection_configured_method, ts_selection_actual_method,
selected_path_branch, path_selection_rule, intermediate_index,
intermediate_selection_method, intermediate_selection_status,
selection_energy_source, scan_profile_schema, scan_attempt_count,
composite_point_count, intermediate_confidence, selection_source,
resolution, s2_state, seed_evidence, ts_search_seed, int_search_seed,
has_independent_int, rejection_reason, s3_dispatch{}, rescue{},
status, confidence, degraded_reasons[], nodes[{role, xyz, frame_index,
point_id, source_attempt, selection_rule, selection_actual_method,
energy_source, confidence, usable_for_s3}...]
```

> ⚠️ **契约 §5.3 与这份 manifest 不符。** 契约写的是 `ts_guess.status` / `intermediate.status` / `scan_profile.summary` / `forming_bonds`。实际：顶层**没有** `ts_guess` 也没有 `intermediate` 键（`ts_guess` 只存在于 `scan_profile` 文件的 `selections.ts_guess` 内，`peb_engine.py:2632`）；`intermediate.status` 实际叫 `intermediate_selection_status`；`scan_profile` 是**字符串路径**不是对象。→ 按契约写 S2 读取器会静默拿到 `None`。这是必须记入 V5 的缺陷清单。

### 4.4 S3 / S4 `{S3_LowLevel|S4_HighLevel}/manifest.json`（读码，`refinement_manifest_v1`）

顶层：`schema_version, stage, fidelity, profile_id, run_id, structures[], stale_outputs_archived_to, scheduling{}, summary{status→count}, provenance{}`（`manifest_io.py:38-45` + `_write_manifest` :3610ff）

`structures[i]` 共 **58 个字段**（`engine.py:3509-3615`），按 F 的用途分组：

- **身份**：`id, role, kind, structure_id, variant_id, branch_id, pathway_id, parent_structure_id, parent_structure, source_stage, seed_state, charge, multiplicity`
- **几何**：`input_xyz, canonical_xyz, opt_xyz, opt_output, last_geometry_path, stop_geometry_path, geometry_hash, forming_bonds, warmup_xyz`
- **能量**：`opt_energy_hartree, sp_status, sp_energy_hartree, sp_output, thermochemistry{}`
- **热化学 dict（12 键）**：`gibbs_free_energy_hartree, enthalpy_hartree, single_point_energy_hartree, frequency_energy_hartree, frequency_gibbs_free_energy_hartree, frequency_enthalpy_hartree, ensemble_gibbs_correction_hartree, ensemble_enthalpy_correction_hartree, geometry_level, frequency_level, single_point_level, temperature_K, standard_state, qrrho, ensemble_correction_id, geometry_consistent`
- **频率**：`frequency_status, frequency_output, frequencies_cm1[], imaginary_frequencies_cm1[], frequency_zero_point_energy_hartree, frequency_thermal_energy_hartree, frequency_enthalpy_hartree, frequency_gibbs_free_energy_hartree, frequency_gibbs_correction_hartree, frequency_hessian_path, canonical_frequency_status, canonical_frequency_output, canonical_frequency_energy_hartree, canonical_frequencies_cm1[], canonical_imaginary_frequencies_cm1[], canonical_zero_point_energy_hartree, canonical_thermal_energy_hartree, canonical_enthalpy_hartree, canonical_gibbs_free_energy_hartree, canonical_gibbs_correction_hartree, canonical_hessian_path`
- **分类**：`ts_classification{hessian_index, curvature_class, mode_identity, stationary_point_class, alignment_score?}, int_classification{}, minimum_classification{}`
- **可用性**：`ml_usability{9 keys}, usable_for_ml, identity_status, resolved_kind, resolved_identity, status, error`
- **审计**：`steps[{code,name,status,attempt_id,reason,sub_steps[],extra{}}], attempt_history[], pass2_rescue_attempts[], current_attempt_id, canonical_attempt_id, rescue_winning_method, optimization_monitor{}, mapping_audit, atom_mapping, mapping_required`
- **IRC**：`irc_status, irc_endpoints{}`（仅 rescue 支路）
- **S1 内嵌**：`s1_manifest, s1_ensemble_thermodynamics, s1_thermochemistry_status, ensemble_thermochemistry_correction_hartree`
- **preflight**：`preflight_status, warmup_status, warmup_used, warmup_constraints, warmup_max_cycles, warmup_error, opt_status, opt_initial_hessian, opt_error`

### 4.5 F 的六个交接字段体检

| F 需要 | S0 | S1 | S2 | S3/S4 | 结论 |
|---|---|---|---|---|---|
| `asset_id` | ❌ | ❌ | ❌ | ❌（但 `run_id`+`structure_id` 可派生） | **RPH 不补，F 派生即可** |
| `geometry_sha256` | ❌ | ❌（只有 `selected_xyz_hash`） | 只对 `product_xyz` 有 file_signature | ✅ `geometry_hash` :3556 | **S1 缺口**；S3/S4 够 |
| `units` | 隐含在字段名 | 隐含 | 隐含 | ✅ `thermochemistry.temperature_K` / `standard_state` / `*_level` | **靠命名契约，非显式** |
| `method` | ✅ `reaction_type`/`cyclo_mode` | ✅ `b973c_electronic_model` 等 | ✅ `method`, `scan_profile_schema` | ✅ `profile_id` + 三处 `*_level` | **够用**（但三套命名体系，见 D-4） |
| `evidence` | `provenance{}` | `sp_output` + `pipeline_log` + `scheduling_summary` | `scan_profile` 路径 + `nodes[]` + `rescue{}` | `steps[]` + `attempt_history[]` + 各 `*_output` 路径 | **结构性有**，但无统一 `evidence` 容器 |
| `status` | — | ✅ `thermochemistry_status` / `pipeline_log[].failed` | ✅ `status` / `confidence` / `degraded_reasons` | ✅ `status`/`opt_status`/`sp_status`/`canonical_frequency_status`/`irc_status`/`identity_status` | **够用** |

---

## 5. 必须新写的模块清单

> 参照物是仓库里同类的成熟实现：`charge_reader.py` 189 行（3 解析器 + 回退）、`fchk_reader.py` 468 行（格式解析 + 派生量）、`manifest_io.py` 119 行（读写 + 2 个 legacy 适配）、`ensemble_thermo.py` 95 行（纯数学）、`ml_quality.py` 44 行（9 个门）。

| 模块 | 职责 | LOC | 依据 / 参照 |
|---|---|---|---|
| `rph_schemas/feature_schema.py` | `SCHEMA_VERSION`、`FeatureSpec`（frozen dataclass，V4 契约 §2.1 十字段 + V5 增 `entity_scope`）、`MissingReason` 四值枚举、`get_schema_signature()` | **200–280** | 契约 §2.1/§3.2/§4.2 已是伪代码，主要是落地 + 校验 |
| `rph_features/units.py` | hartree↔kcal/mol↔eV↔kJ、Å、cm⁻¹；单位标记强制；唯一的换算点 | **60–100** | 契约 §1.1 把单位放进列名，换算只做一次 |
| `rph_features/asset_index.py` | 扫 `S0_Mechanism`/`S1_ConfSearch/{v}`/`S2_PEB/{v}`/`S3_LowLevel`/`S4_HighLevel` + 未来 `qc_asset.v1.json`；构造 `Asset{asset_id, stage, role, variant_id, path, geometry_sha256, method, units, status, evidence_pointers}`；派生 `asset_id = f"{run_id}:{stage}:{structure_id}"`；S1 候选现算 sha256 | **350–480** | 全新；全库无对应物。逻辑上最像 `v4_orchestrator.py:1156-1200` 的投影 + `artifact_reconciler.py`(204) 的扫描套路 |
| `rph_features/manifests.py` | 各阶段**校验式**读取：schema_version 白名单、`geometry_hash` 与 `canonical.xyz` 对账、`profile_id` 与理论段对账、端点 `forming_bonds` 跨结构一致性、`ml_usability` 与原始 status 自洽；legacy 走 `read_refinement_manifest` | **250–380** | `manifest_io.py` 只有 52 行的"读"，校验 0 行，必须新写 |
| `rph_features/f1_electronic.py` | ① 从 ORCA `.out` 解析 `ORBITAL ENERGIES` → HOMO/LUMO/gap（**零重算**）；② 反应中心电荷：走 `.gbw → orca_2mkl → molden → Multiwfn` 或直接读 gbw，**且需要 RPH 侧配合**（见 §7）；③ 键级（Mayer/Wiberg）：同上；④ 把 `fchk_reader.py` 的 HOMO/LUMO/CDFT 数学移植到 ORCA 语境 | **260–450** | ① 确定可做（实测 181/181）；②③ 的 LOC 高度依赖 RPH 侧决策，见 §8 的敏感性 |
| `rph_features/f2_ensemble.py` | ① 调用现成 `calculate_ensemble_thermodynamics` 复算/校验 Z_rel；② **几何规则层**：中心距离/夹角区间命中 → `n_hit/n_valid`、最低命中构象相对最低构象能量（预组织能）；③ 规则版本化（`rule_id` + 阈值 + 单位写进 FeatureSpec） | **260–400** | ① 可直接 import；②③ 全新（契约 C1 无此概念） |
| `rph_features/f3_path.py` | ① 按 `forming_bonds` 把端点归边，算 ΔE‡ / ΔE_rxn（电子能 + 可选 Gibbs，两条轨）；② 成键距离 `r1/r2`、异步性 `asynch=|r1−r2|`、`asynch_index`、`rg_ts`；③ 模式证据（读 `ts_classification` 标量 + 必要时读 `canonical_hessian_path` 重算本征矢）；④ 端点证据（`irc_endpoints` 或标记缺失）；⑤ 多步能量序列（依赖 P 的 `reaction_graph`） | **300–450** | 几何量全是 `geometry_tools.py` 的现成调用；②③④ 的编排与新 schema 是新活。**读 hessian 的解析逻辑已在 `engine.py:1298-1539`，但是 4389 行类里的私有方法，F 不能 import → 要抄或要 RPH 提升** |
| `rph_features/f4_pair.py` | 固定 A/B 顺序、`ΔX_AB = X_A − X_B`；同参考/单位/方法/覆盖校验；交换后变号自检；缺副路径输出带原因的缺失 | **140–220** | 契约 C7 只有 major/minor 固定差，对偶化是新活 |
| `rph_features/extract.py` | `extract_features(graph, asset_index, feature_specs)` 编排：声明→抽取→缺失归因→`source_asset_ids` 回填；**保证 QC 调用数 = 0**（可断言） | **180–260** | 契约 §2.2 的 base `run()` 骨架；`multiwfn_runner.py:609` 的 status/reason 模式 |
| `rph_features/dataset.py` | 长表组装（`entity_id × feature_id` 稀疏写出）、`nan_policy` 三值**执行**、结构层 `skip_reason`、`feature_meta.json`、签名写入目录名 | **320–460** | 契约 §3.1 的四条规则 + §4.2；**宽→长是重写，不是移植** |
| `rph_features/io_parquet.py` | parquet 写出（需新增 `pyarrow`）；schema 固定（`entity_id:str, feature_id:str, value:f64, unit:str, status:str, feature_version:str, profile_id:str, source_asset_ids:list<str>`） | **100–180** | 全新；无 pyarrow 则退化 CSV/JSONL |
| `rph_features/cli.py` | `extract --run-root --specs --out`；`--no-qc` 断言；`--json` 摘要 | **100–160** | 参照 `v4_orchestrator.main()` / `scripts/` 的习惯 |
| **源码小计** | | **2 520–3 820** | |
| **测试** | 每模块单测 + 一个端到端 `_smoke_s1` fixture 回归 + "0 QC 调用"断言 + 签名稳定性 + 交换 A/B 变号 | **900–1 400** | 无 golden S3/S4 产物 → fixture 要手工造（见 §6） |
| **合计** | | **3 420–5 220** | |

**不属于 F 线、但被 §6 一并提及的**：`rph_ml`（训练核心、分组折、消融、OOF）——本次不计入。若一并启动，按其伪代码规模另有 **1.5k–2.5k LOC**。

---

## 6. 缺的底层能力

| # | 缺什么 | 现状证据 | 补法 | 归属 |
|---|---|---|---|---|
| G-1 | **原子电荷产出** | 181/181 `.inp` 含 `nopop`（`orca_input_renderer.py:69`）；362 `.out` 中 0 个有 Mulliken/Loewdin | (a) SP 路由加 `Print[P_Mulliken] Print[P_Loewdin] Print[P_MayerBond]`；(b) 或落 `orca_2mkl → .molden` 波函数资产；(c) F 端读 `.gbw`（二进制，不推荐） | **RPH 侧**（改路由/加产物）＋ F 侧（解析） |
| G-2 | **Hirshfeld 解析骨架** | 全库 0 命中 | 从零写；且需要 G-1 先解决产出源 | F 侧（解析）+ RPH（产出） |
| G-3 | **Mayer / Wiberg 键级** | 全库 0 命中；`.property.txt` 无键级 | 同上；ORCA 需 `%output Print[P_MayerBond]` | 同上 |
| G-4 | **xTB 电荷路径** | `xtb_runner.py` 只传 `--chrg`，从不请求/解析布居 | 若坚持要 xTB 电荷，需在 CENSO-LITE 后加 `--pop` 并写解析器；**但 xTB 电荷不能与 DFT 电荷混用**（不同方法栈，违反 F4 同参考要求） | **建议：不做** |
| G-5 | **几何一致性判定（有意义的）** | `geometry_consistent = (freq_geometry_hash == sp_geometry_hash)`（`engine.py:3206`），而 pass3 里两者都被赋成同一个 `canonical_geometry_hash`（`:2849`、`:2925-2926`）→ **结构上近恒真** | 要真正的判定，得比"freq 实际用的几何"与"canonical.xyz"的内容哈希，或比 Hessian 的参考几何；现有字段不能承担 | **RPH 侧** |
| G-6 | **`ml_usability` 门与契约不符** | 实现 `ts_descriptors = (kind=="ts" and ts_frequency_valid)`（`ml_quality.py:29`），`ts_frequency_valid` 只由 `stationary_point_class == "valid_target_ts"` 派生（`engine.py:3340-3344`）→ **不看 `canonical_frequency_status == "complete"`**；契约 §5.6 要求两者都看 | 补门 → 现存 manifest 的 `ml_usability` 语义变化 → 需 manifest 版本号或 `profile_id` 版本 | **RPH 侧** |
| G-7 | **`geometry_consistent` 被丢弃** | `ml_quality.py:21` 就是 `_ = geometry_consistent` | 接进门（与 G-6 一起做）；单独做收益低（因 G-5） | **RPH 侧** |
| G-8 | **构象级几何哈希** | S1 候选只有相对路径 `xyz` | F 现算 sha256（便宜、只读、不改 RPH）；只有想省 CPU 时才需 RPH 落盘 | **F 侧即可** |
| G-9 | **`asset_id` 命名空间** | 全库 0 命中 | F 用 `run_id:stage:structure_id` 派生；P/C 线若有 `qc_asset.v1.json` 则以它为准 | **F 侧** |
| G-10 | **掩码 / 有效性掩码** | 没有统一掩码；只有逐字段 `*_status` 和 `ml_usability` 9 键 | 契约 §3.1 的四条规则就是掩码规格；长表要多一列 `status` 承载 | **F 侧** |
| G-11 | **多步路径模型** | 只有 `variant_id/branch_id/pathway_id`（分支级）；无 step 级有序序列 | 等 P 线的 `reaction_graph.v1.json`（V5 §4）；F3 消费 | **跨线依赖（P）** |
| G-12 | **TS 常规端点证据** | `irc_endpoints` 只在 `irc_midpoint_recovery` rescue 写（`engine.py:2605`/`:2642`） | 要么 RPH 在 TS 验证后必跑双向 IRC 并落端点身份，要么 F 声明该特征缺失（`NA_STRUCTURE` 不合适，应 `MISSING_MANIFEST_ENTRY`） | **RPH 侧 / 或接受缺失** |
| G-13 | **parquet 依赖** | `.venv` 无 pyarrow | 新增 `pyarrow>=15` 到 `requirements.txt` | **工程决策** |
| G-14 | **golden S3/S4 fixture** | `RPH_Test_Results/s2_gfn2_benchmark_alpb_v2` 不存在；磁盘仅 `Output/_smoke_s1`（S0+S1 实产物） | 造 2–3 个手工 S3/S4 manifest 样本（含 degraded / 失败 / 无 INT 三类），或用真实小体系跑一次 S3 | **F 侧（造 fixture）** |

---

## 7. 边界：RPH 侧要补的接口 vs 纯 F 包内部的活

这张表决定分工怎么切。

### 7.1 RPH 侧要补的接口（发布方义务，改 `rph_core/`）

| R-1 | 内容 | 为什么必须在 RPH 侧 |
|---|---|---|
| R-1 | **SP 路由去掉 `nopop`**，改为显式 `Print[P_Mulliken] Print[P_Loewdin] Print[P_MayerBond]`（或按配置开关） | 只有生成方能决定写什么进 `.out`；F 侧无法在不重算的前提下产出电荷 |
| R-2 | **波函数资产落盘策略**：保证每个 S3/S4 资产的 `.gbw` 保留，或提供 `orca_2mkl --mkl_to_molden` 的标准产物 | F 要跑 Multiwfn（若走那条路）必须有 `.molden`；现在只有 orphaned 的 `multiwfn_runner.py` 接受 `.fchk/.wfn/.wfx` |
| R-3 | **`compute_ml_usability` 补 `canonical_frequency_status` 门 + 启用 `geometry_consistent`**（G-6/G-7） | 该函数是 S3/S4 manifest 的唯一门源（生产调用点 `engine.py:2718/2733/2927`）；F 只读不改 |
| R-4 | **几何一致性判定语义**（G-5）：现字段近恒真，需要改成可比的对象 | 哈希在生成期才有意义 |
| R-5 | **S2 manifest 契约同步**（§4.3）：要么把 `ts_guess.status`/`intermediate.status` 加回 manifest，要么改 `V4_ML_CONTRACT.md` §5.3 | manifest 结构由 RPH 拥有 |
| R-6 | **S1 候选级 `geometry_sha256`**（可选）：省 F 的 CPU | 可选，F 现算只需 ms 级 |
| R-7 | **TS 端点证据常态化**（G-12，可选，成本高：每个 TS 多一次双向 IRC） | 若不做，F 声明缺失即可 |
| R-8 | **manifest 加显式 `units` 块**（可选）：现在靠字段名后缀 | 契约已经把单位写进列名，属"可接受的现状" |
| R-9 | **`layout_contract.py` 死契约清理**（`S4_Data` / `features_raw.csv` 与现布局不符） | 会误导后来的实现者 |

**R-1/R-2 是硬阻塞**：不解决，F1 的"反应中心电荷与键级"这一整族只能输出 NaN + `MISSING_ARTIFACT`。**R-3 是软阻塞**：不解决，F 可以自己从原始 `*_status` 重新推导门（`canonical_frequency_status` + `stationary_point_class` 都在 manifest 里），但要额外 ~80–120 LOC 且与 V4 契约语义分叉。

### 7.2 纯 F 包内部的活（不改 RPH，只读文件）

- `rph_schemas`：`FeatureSpec` / `SCHEMA_VERSION` / `missing_reason` / `schema_signature`
- `asset_index.py`：扫描与 `asset_id` 派生（用 `run_id` + `structure_id` + 现算 sha256）
- `manifests.py`：校验式读取（schema/哈希/理论等级/端点一致性）
- `units.py`：唯一换算点
- F1 的 HOMO/LUMO 解析（现成 `.out` 就够，**零重算**）、F1 的降级标记
- F2 全部（含几何规则层 `n_hit/n_valid`、预组织能）
- F3 的几何量与能量差编排、模式标量消费、端点证据消费与缺失归因
- F4 全部（对偶、变号自检、同参考校验）
- `dataset.py` 长表组装、`nan_policy` 执行、`skip_reason`
- `io_parquet.py` 写出
- 全部测试 + fixture（G-14）

### 7.3 一条重要的判据

> **F 可以做到"QC 调用次数 = 0"**——前提是接受 F1 的电荷/键级缺失。
> 如果要求 F1 完整，则必然破坏"0 QC 调用"这条硬约束（要么 RPH 改路由重算 SP，要么 RPH 落 molden）。§6 同时写了"QC 调用次数应为 0"和"电荷与键级"，这两条在现状下**互斥**，需要在 V5 里显式拍板。

---

## 8. 结论

### 8.1 新增代码量

| 口径 | LOC | 说明 |
|---|---|---|
| **源码** | **2 500–3 800** | 12 个模块，见 §5 |
| 含测试 | **3 400–5 200** | 测试按 0.35–0.37× 源码估（本仓库 `tests/` 71 个文件对 `rph_core/` 的密度偏高，故取中值） |
| 其中"可搬/可抄"部分 | ≈ **400–600** | `fchk_reader` 的 HOMO/LUMO/CDFT 数学、`ensemble_thermo` 的配分函数、`geometry_tools` 的几何量、`manifest_io` 的 legacy 适配、`multiwfn_runner` 的 status/reason 模式、`v4_orchestrator:1156` 的投影写法 |
| 真正从零设计 | ≈ **2 100–3 200** | 长表 schema、`asset_index`、校验层、F1 电荷路径、F2 规则层、F4 对偶、dataset 组装 |

**敏感性**：F1 的 LOC 区间（260–450）由 RPH 侧决策决定——若 R-1/R-2 落地，F1 取上限（要写 3 个新解析器）；若维持 `nopop`，F1 取下限甚至更低（只写 HOMO/LUMO，其余全 `MISSING_ARTIFACT`）。**整体区间不受影响，只影响"特征覆盖度"。**

### 8.2 人力估算

假设 1 名熟悉本仓库的分析化学/科学计算背景开发者（读得懂 ORCA 输出、明白 ΔE‡ 与 ΔE_rxn 的区别）：

| 项 | 乐观 | 悲观 |
|---|---|---|
| 契约落地（`rph_schemas` + `units` + `asset_index` + `manifests`） | 5 | 9 |
| F1–F4 四个特征族 | 6 | 14 |
| `dataset.py` 宽→长 + `nan_policy` + 签名 | 3 | 8 |
| CLI + parquet 落地 + 依赖引入 | 1 | 3 |
| 测试 + fixture 自造（无 golden S3/S4） | 3 | 6 |
| **合计** | **18 人日** | **40 人日** |

- 中位估计 **≈ 26 人日**（约 5 个工作周单人）
- **不含**：`rph_ml`（另 1.5k–2.5k LOC）、RPH 侧 R-1/R-2/R-3/R-5 的改动（另 **6–12 人日**，且涉及重算 SP 的机时）、P 线的 `reaction_graph`（F3 多步序列的硬前置）
- 若 R-1/R-2 不做，可省 **3–5 人日**，代价是 F1 电荷/键级族全灭

### 8.3 置信度

| 结论 | 置信度 | 理由 |
|---|---|---|
| 外部包不存在 | **高** | 目录 + pip 双重核过 |
| S0/S1 manifest 字段清单 | **高** | 有磁盘实产物，逐 key 打过 |
| S3/S4 manifest 字段清单 | **中高** | 来自 `_build_structure_payload`（`engine.py:3500-3615`）与 `refinement/AGENTS.md` 双向一致；**但本机无任何 S3/S4 实产物可对账** |
| S2 manifest 字段清单 | **中** | 仅读码（`_write_s2`）；本机无 S2 产物 |
| `nopop` / 电荷缺失 / HOMO-LUMO 可得 | **高** | 181 个 `.inp`、362 个 `.out`、181 个 `.gbw` 全量统计 |
| V4_ML_CONTRACT 覆盖约 70% 语义 | **中高** | 逐节读完并和代码对过；"70%"是主观权重 |
| **LOC 区间** | **中**（±35%） | 无 golden fixture，模块边界已清但单模块规模仍会漂 |
| **人日区间** | **中低**（±60%） | 依赖 3 个未决的跨线决策（R-1/R-2、P 的 graph、parquet） |

### 8.4 给 V5 §6 的修正建议（三句话）

1. 把 §6 的"`charge_reader.py` 现支持 NBO/CM5/Mulliken"改写为：**代码在但 V4 零调用、且格式是 Gaussian 系；ORCA 路由带 `nopop`，现有产物无任何原子电荷**。这句话不改，F 的成本会被系统性低估。
2. 把 §6 的"以 `read_refinement_manifest` 读取并校验"改写为：**读取走它，校验要 F 自己写**（该函数 119 行内无任何哈希/理论等级/端点校验）。
3. 在 §6 增加一行：**`docs/V4_ML_CONTRACT.md` 是本线的语义规格来源**，并把"宽表 ↔ 长表"的映射写成一张显式转换表，否则两个实现者会对 `feature_version` 与 `schema_signature` 的关系各写一套。

---

## 9. 未核实（明确标注）

- ❌ **S3/S4 manifest 的实产物**：本机无任何 `S3_LowLevel/` 或 `S4_HighLevel/manifest.json`（`RPH_Test_Results` 不存在，`Output/` 只有 `_smoke_s1`）。字段清单来自写入端代码，**没有读端对账**。
- ❌ **S2 实产物**：同上，仅代码。
- ❌ **S3/S4 结构的 `.gbw` 是否保留**：S1 目录实测保留；S3/S4 的输出回收路径未逐条核（`qc_interface.py` 的 `forbidden_patterns = ['*.rwf','*.int','scratch']` 不含 gbw，推测保留，但未验证）。
- ❌ **`orca_2mkl` 是否可用 / 是否有版本兼容问题**：未执行任何二进制。
- ❌ **Multiwfn 是否安装、版本、`molden` 输入是否可解析**：`multiwfn_runner.py:124` 有 `_get_multiwfn_version()`，但已删/permission 未查；未运行。
- ❌ **V5 §6 的 F1–F4 与本表 34 列基线的逐列对应**：只做到"族"级对应（F1↔C8、F2↔C1、F3↔基线 thermo/geom/ts/int、F4↔C7），**没有做到列级**——因为 V5 没给 F1–F4 的列清单。
- ❌ **`data/v5/nitrone_3plus2_dataset_20261130.xlsx` 的内容与本线的关系**：属 T 线，未展开（仅确认文件存在，14.9 KB，`openpyxl` 可用）。
- ❌ **`rph_ml` 的规模**：只按 V5 §7 伪代码粗估（1.5k–2.5k LOC），未审计。
