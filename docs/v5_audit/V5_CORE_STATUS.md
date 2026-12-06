# V5 核心三块状态审计：契约 / P / C

- 审计对象：commit `aae6cac feat(v5): implement stage-1 P/C/F/T pipeline with M0 integration` 及其 6 行未提交改动
- 审计方式：只读代码审阅 + 只读可复现探针（不启动 QC、不改源码、不提交）
- 审计日期：2026-12-01
- 结论一句话：**契约与 P 线是真实现；C 线的规划/台账/画像也是真实现，但执行器是壳，资产里的"证据"全部由 `job_key` 合成。**

复现命令（本次实际执行）：

```bash
# 只读探针（不写仓库）
python3 -c "from rph_core.v5 import contracts; ..."      # 哈希不变性
.venv/bin/python -m pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py \
    tests/test_v5_planning.py tests/test_v5_features.py tests/test_v5_ml.py \
    tests/test_v5_m0_integration.py
# -> 147 passed in 34.35s（依赖未提交的 6 行 contracts.py 改动，见 §1.6）
```

---

## 0. 状态总表

| 组件 | 位置 | 状态 | 证据 | 缺什么 |
|---|---|---|---|---|
| 契约：schema 清单 + 版本号 | `rph_core/v5/contracts.py:44,50-58` | **真实现** | `V5_VERSION="5.0.0-stage1"`；8 个 `SCHEMA_*`、13 个 `FILE_*`；每个 validator 强制 `schema_version` | — |
| 契约：实现形态 | `contracts.py:94` | **真实现（非 Pydantic）** | 纯 stdlib + `ContractError` + 手写 `require_*`；整个模块零第三方依赖（docstring `contracts.py:12-15`） | 无运行时模型校验；校验靠调用方自觉 |
| 契约：规范化哈希 | `contracts.py:362-430` | **部分** | `content_hash` 只剥离**顶层** `GRAPH_HASH_EXCLUDE_KEYS`（`contracts.py:79-86`） | 嵌套字段（pathway/step 的 `review_status`、`endpoint_basis`）会改哈希（探针 §1.4） |
| 契约：parquet 列 / 枚举 | `contracts.py:102-205,212-312` | **真实现（仅定义）** | SPECIES/PATH/PAIR/OBSERVATION/FOLD/OOF 列；LEVELS/ROLES/JOB_TYPES/STATUSES/PATHWAY_KINDS/VALUE_KINDS/UNITS | C 侧不强制列；实际执行在 F/T |
| 契约：validator 覆盖率 | `contracts.py:499-676` | **部分** | graph/qc_asset/features_index/column 四个 | 无 `obligations.v1`、无 `run_manifest.v1` validator；`LEVEL_REQUIRED_JOB_TYPES`（`contracts.py:200-205`）定义后**全仓无人使用** |
| P：`compile_graph` | `mechanism/api.py:99-122` → `compile.py:800-923` | **真实现** | 真的把 candidates+edits 编译成 species/steps/pathways；不 import 任何 V4 `steps.*`/`s0_record` | 多步路径不校验步骤衔接；不强制 precursor→active_species 角色链 |
| P：化学校验（6 类） | `mechanism/checks.py:501-815` | **真实现** | 分子式守恒/总电荷/多重度奇偶/映射唯一/键级变化/可变键编辑数量，逐项有实现（§2.3） | 多重度只查奇偶，不查电子数守恒、不查 S²；H 原子不在映射空间 |
| P：模板 | `mechanism/templates.py:77-106` | **真实现** | 真的 `yaml.safe_load(config/mechanism_templates.yaml)`；`[3+2]` 局部规则 `templates.py:33-39` | 之前"无人读取"的结论已作废（§2.4） |
| P：PEB 输入 | `mechanism/peb_inputs.py:74-145` | **部分** | 真调用 `resolve_peb_forming_bonds`（`:96-101`）并交叉核对（`:107-112`） | **无生产调用方**：全仓仅 `tests/test_v5_mechanism.py:659,695,714` 调用；CLI/runner 都不接 |
| P：models | `mechanism/models.py:30-192` | **真实现** | 5 个 dataclass，字段清单见 §2.6 | `a_xyz_idx/b_xyz_idx` 永远为 `None`（无消费方回填） |
| C：`plan_jobs` | `planning/obligations.py:569-707` | **真实现** | 三阶段展开（物种 → 逐路径逐步 → 孤儿 TS），依赖方向校验（`:709-729`） | 不记化学计量 νᵢ；不生成前络合物；无跨级（L3→L2）依赖边 |
| C：profiles L1–L4 | `planning/profiles.py:80-133` + `config/defaults.yaml:853-1040` | **真实现** | 四档都在；方法/基组/溶剂一律读 `v5:` 段（`profiles.py:315-348`） | **算法计划本身硬编码在 Python**（`_LEVEL_JOB_PLAN`）；L4 只规划 active_species（与 `contracts.py:104` 描述不符） |
| C：一几何多 SP | `profiles.py:110-117`；`obligations.py:613-622,553-564` | **真实现** | L2 同时有 `single_point`(r2SCAN-3c) + `single_point_bridge`(wB97X-3c)，二者 `depends_on` 同一个 `geometry_opt`/`ts_opt` | 依赖只是 id，不校验"同一几何"；无能量差派生 |
| C：`run_pending` | `planning/runner.py:165-511` | **壳** | `_execute_skeleton`（`:103-138`）：dry_run 直接 `{"status":"done"}`；`real_skeleton` 只 `Path(executable).exists()`，从不启进程；**全仓 `rph_core/v5/` 无一处 import `qc_jobs`** | 真实 QC 分发路径完全不存在（§3.3） |
| C：SQLite 台账 | `planning/store.py:25-347` | **真实现** | `job_state.sqlite`：PK=job_key、`acquire` 原子租约（`:233-255`）、`job_attempts` 表、`max_attempts` 重试、`mark_failed(preserve_asset_id=…)` | `resume` 标志无行为差异（§3.3）；无心跳/陈旧租约回收以外的崩溃恢复 |
| C：资产 | `planning/assets.py:484-546` | **部分** | 字段齐（含 `geometry_sha256/engine/engine_version/units/files/evidence/status`） | `geometry_sha256`、`files[].sha256`、`energy.hartree`、`frequencies_cm1` 全部由 `job_key` 派生；`files` 指向的路径**从不落盘**（§3.5） |
| CLI `rph-p` | `bin/rph-p:15` → `mechanism/cli.py:29-156` | **真实现** | 薄壳 + argparse，`compile` 子命令，退出码 0/2 | 无 `peb`/增量 revision 子命令 |
| CLI `rph-c` | `bin/rph-c:14` → `planning/cli.py:170-217` | **真实现（薄壳）** | `plan/run/resume` 三子命令，`--resources` 支持文件或内联 JSON | `run` 默认 `{"kind":"real"}`（`cli.py:127`）而帮助文本说 dry-run 是默认；且 CLI 无 `--executable` 参数，真跑必然全失败（§4） |

---

## 1. 契约层 `rph_core/v5/contracts.py`

### 1.1 有哪些 schema，什么实现形态

| schema id | 常量 | 行 | 产物文件 | validator |
|---|---|---|---|---|
| `reaction_graph.v1` | `SCHEMA_REACTION_GRAPH` | `:50` | `reaction_graph.v1.json` (`:60`) | `validate_reaction_graph` `:522-610` |
| `qc_asset.v1` | `SCHEMA_QC_ASSET` | `:51` | `qc_asset.v1.json` (`:61`) | `validate_qc_asset` `:613-657` |
| `features.v1` | `SCHEMA_FEATURES_INDEX` | `:52` | `features.v1.json` (`:65`) | `validate_features_index` `:660-669` |
| `observations.v1` | `SCHEMA_OBSERVATIONS` | `:53` | `observations.parquet` (`:66`) | 无（T 侧 `rph_ml/observations.py:239`） |
| `folds.v1` | `SCHEMA_FOLDS` | `:54` | `fold_assignments.parquet` (`:67`) | 无（T 侧 `rph_ml/folds.py:145`） |
| `oof.v1` | `SCHEMA_OOF` | `:55` | `oof_predictions.parquet` (`:68`) | 无（T 侧 `rph_ml/oof.py:36`） |
| `coverage.v1` / `evaluation.v1` / `job_state.v1` | `:56-58` | | `coverage.v1.json`、`evaluation.v1.json`、`job_state.sqlite` (`:69-71`) | 仅 `job_state` 由 `store.py:121-125` 写 meta 表 |

**实现形态：不是 Pydantic，也不是 dataclass。** 全部是「普通 dict + 手写 validator 函数」。`contracts.py:12-15` 明确"只 import 标准库"，因此交换格式在磁盘上是无类型 JSON；内存里的类型只出现在 P/S 各自内部（`mechanism/models.py` 是 dataclass，`planning/profiles.py:257` 是 frozen dataclass，但对外都 `to_dict()`）。`pyproject/pyrightconfig.json` 里的 pydantic 依赖在本模块未被使用。

**版本号有三级，不统一：**

- 库级 `V5_VERSION = "5.0.0-stage1"`（`:44`）
- 资产级 `schema_version` 字段（每个 payload，validator 用 `validate_schema_version` `:499-502` 强制）
- 配置级 `config/defaults.yaml:811` `schema_version: rph_v5_config_v1`；profile 另有 `PROFILE_SCHEMA="v5_profile.v1"`（`profiles.py:27`）
- `planning/cli.py:100` 的 obligations、`runner.py:40` 的 run_manifest 也有各自的 `*_schema` 字面量，但**没进 contracts 常量表**，于是 `SCHEMA_*` 与实际写出值存在两套真源。

### 1.2 规范化哈希怎么算

链路：`normalize_payload`（`:362-381`）→ `canonical_json`（`:384-396`）→ `hash_json`（`:407-411`）→ `content_hash`（`:414-430`）。

- 递归排序 dict 键、tuple→list、set→排序 list；
- float 圆整到 `HASH_FLOAT_DECIMALS = 8`（`:75`），遇到 NaN/Inf 直接 `ContractError`（`:373-376`），因此不会出现"同一批数据因 BLAS 噪声换 cache key"；
- `json.dumps(sort_keys=True, ensure_ascii=False, separators=(",",":"), allow_nan=False)`，UTF-8 → sha256；
- `content_hash` 只剥离**顶层**键：`GRAPH_HASH_EXCLUDE_KEYS = (content_hash, created_utc, provenance, review, source, notes)`（`:79-86`）。

### 1.3 标签/条件字段是否被排除 —— 实测（本次跑过）

用一份最小 graph 做四组对照（只读探针）：

| 改动 | `content_hash` 是否不变 | 说明 |
|---|---|---|
| 顶层 `provenance.source_rows` 加一行、`created_utc` 改年份 | **不变** ✅ | 设计目标达成 |
| 顶层新增 `yield_percent`、`conditions.solvent` | **变** ❌ | 这两个键不在 exclude 列表；只是编译器**从不会写**它们，所以现实里"改产率不改哈希"成立 |
| `pathways[0].review_status: approved→pending` | **变** ❌（`graph_id` 同变） | 嵌套字段不受 exclude 保护 |
| `steps[0].review_status` / `pathways[0].endpoint_basis` | **变** ❌ | 同上 |

**结论（重要）**：V5 关键验收项"改产率/标签不应改变化学内容哈希"在**当前编译器输出上成立**，但不是由契约保证的 —— 它依赖 `compile.py:881-904` 构造 payload 时只放固定键。`provenance.py:1-18` 的 docstring 声称"review bookkeeping 永不影响 content hash"，与实测不符：`CompiledStep.to_graph_dict`（`models.py:143-154`）和 `CompiledPathway.to_graph_dict`（`models.py:168-176`）都把 `review_status` 放进了**被哈希的** species/steps/pathways 里。审核状态一旦变化，graph_id 与内容哈希都会变，缓存键（`obligations.py:265-300` 引用了 `graph.content_hash`）随之失效。

### 1.4 parquet 列 / 枚举 / validator

- 列契约：`SPECIES_FEATURE_COLUMNS` `:212-224`、`PATH_FEATURE_COLUMNS` `:227-241`、`PAIR_FEATURE_COLUMNS` `:244-258`、`FEATURE_TABLE_COLUMNS` `:260-264`、`OBSERVATION_COLUMNS` `:267-300`、`FOLD_COLUMNS` `:302`、`OOF_COLUMNS` `:303-312`。全部为 tuple 常量，`validate_column_contract`（`:672-676`）提供执行手段。
- 枚举：`LEVELS` `:102`、`LEVEL_DESCRIPTIONS` `:103-108`、`SPECIES_ROLES` `:111-121`、`JOB_TYPES` `:124-133`、`STATUSES` `:136-144`、`PATHWAY_KINDS` `:148-155`、`REVIEW_STATUSES` `:157`、`VALUE_KINDS` `:160-170`、`FEATURE_FAMILIES` `:173-179`、`UNITS` `:183-197`。
- graph validator 实际校验：`species` 必填 7 键、role∈SPECIES_ROLES、species_id 唯一、multiplicity≥1（`:539-550`）；`steps` 必填 5 键、step_id 唯一、reactants/products 非空且引用已知物种、`bond_edits`≥1、op∈(form/break/change_order)、a≠b（`:552-577`）；`pathways` 必填 5 键、kind/review_status 枚举、step_ids 引用已知步骤（`:579-603`）；若带 `content_hash` 则重算比对（`:605-610`）。**不校验** `atom_map_pairs`、`template_rule`、`order`、`a_smiles_idx`。
- qc_asset validator：文件级只要求 `run_id, profile_id, assets`（`:618`，**`graph_id` 是可选的**，设计文档 3.2 里它是展示字段）；asset 级 11 个必填键（`:623-638`）、level/job_type/role/status 枚举、`units` 必须是对象、`files[]` 必须是相对路径（`:653-656`）、`evidence` 必须是对象（`:657`）。**不校验** `energy` 结构与单位（那在 `assets.py:797-836` 的另一套 validator 里）。

### 1.5 validator 之外的两个真缺陷

1. **`__all__` 里有未定义名**：`contracts.py:728` 导出 `"SCHEMA_FOLD_ASSIGNMENTS"`，但模块只定义 `SCHEMA_FOLDS`（`:54`）。实测 `from rph_core.v5.contracts import *` 抛 `AttributeError: module 'rph_core.v5.contracts' has no attribute 'SCHEMA_FOLD_ASSIGNMENTS'`。任何用星号导入的下游（外部脚本/notebook）会直接崩。
2. **两个 C 产物没有契约**：`obligations.v1`（`obligations.py:42`）与 `run_manifest.v1`（`runner.py:40`）都在写文件，但 `contracts.py` 里没有对应 `SCHEMA_*` 也没有 validator。C→F 的交接面因此比 graph/asset 弱一档。

### 1.6 那 6 行未提交改动：改了什么、为什么有意义

```diff
 def ensure_relative_path(path_value, *, label):
     text = str(path_value or "").replace("\\", "/").strip()
     require(bool(text), ...)
+    # A Windows drive prefix ("C:/...") is absolute on Windows but plain text on
+    # POSIX, where Path.is_absolute() would accept it as a relative path.
+    require(
+        not re.match(r"^[A-Za-z]:", text),
+        f"{label} must be relative, got {text!r}",
+    )
     pure = Path(text)
     require(not pure.is_absolute(), ...)
     require(".." not in pure.parts, ...)
```

（位置：`contracts.py:505-519`，新增 6 行在 `:510-515`。正好 6 行。）

**为什么有意义 —— 这是修复一条已经提交、但在 POSIX 上会红的测试：**

- `tests/test_v5_contracts.py:172-178`（HEAD 里就有）第 177 行断言 `ensure_relative_path("C:/abs/path.xyz")` 必须抛 `ContractError`。
- 在 **Windows** 上 `Path("C:/abs/path.xyz").is_absolute()` 是 `True`，测试通过；在 **Linux** 上它是 `False`，且 parts 不含 `..`，于是 HEAD 的实现在 POSIX 上**接受**了这个路径。
- 我把 `git show HEAD:rph_core/v5/contracts.py` 取到 `/tmp` 单独 import 复现，输出：
  `HEAD version: ACCEPTED the Windows drive path -> committed test ... FAILS on POSIX`。
- 也就是说：**commit 里"147 passed"只在 Windows 检出成立**；补丁让它主机无关。契约测试文档 §1 用的正是 `.venv\Scripts\python.exe`（Windows 路径），作者大概率在 Windows 上跑的。

它同时收窄了一个真实攻击面：`qc_asset.v1.json` 的 `files[].path` 与 `refinement_manifest` 路径都过这个函数，若上游（Windows/WSL 混合、或从工作簿抄来的绝对路径）写入盘符路径，M1 在 Windows 上执行时 `out_dir / path` 会**逃出** run 目录。建议：连同测试一起提交，别丢。

---

## 2. P 线 `rph_core/v5/mechanism/`

### 2.1 `compile_graph` 在哪、签名是什么

- 公开入口：`mechanism/api.py:99-122`

  ```python
  def compile_graph(
      structure_candidates: Mapping[str, Any] | Path | str,
      approved_edits: Mapping[str, Any] | Path | str,
      template: str | Mapping[str, Any] = "[3+2]",
      *, revision: int = 1,
  ) -> dict[str, Any]
  ```
- 实现主体：`mechanism/compile.py:800-923`（933 行的模块）。
- 输入是两个**版本化交换文件**：`structure_candidates.v1`（T 的导入器投影，只有 source_row_id/experiment_id/substrate_smiles/product_smiles/doi）与 `approved_edits.v1`（人工核定的 species/steps/pathways）。

### 2.2 它真的能做「原始前体 → 活性物种 → 基元步骤 → 产物」吗？

**是真编译，不是包装 V4 的 S0 记录。** 证据：

- `mechanism/` 全包**不 import** 任何 `rph_core.steps.*`、`mechanism_classifier`、`s0_record`（全仓 grep 仅命中 docstring 里对 `FidelityProfile` 的类比 `profiles.py:261`）。它只依赖 `contracts`、RDKit、以及 `peb_inputs.py:21-25` 的 `rph_core.utils.atom_mapping`。
- 角色链是**被表达**的：`SPECIES_ROLES` 含 precursor/active_species/dipolarophile/complex/intermediate/ts/product/byproduct；`origin.precursor_species_ids` 建前体层（`checks.py:373-385`、`compile.py:448-463`），净变化（#33/#34 型）落成 `provenance.net_change_notes` 而不是伪造成守恒边（`compile.py:456-463`）。
- 逐行编译：`_compile_row`（`compile.py:290-488`）→ 物种校验 → 步骤校验 → 路径校验 → 三层过滤（`_filter_row_pathways:677-732`、`_collect_kept_steps:735-750`、`_retain_species:753-778`）。
- 拒绝伪造：无核定编辑→`unresolved`（`:855-866`）；无显式产物→`pending`（`:638-645`）；产物不在候选中→`pending`（`:646-656`）；dr 值/自动翻面→`pending`（`:553-570`）；缺副产物→`pending` 且不复制主产物（`:719-729`）。与设计文档 §4 验收项一致，测试也覆盖（`tests/test_v5_mechanism.py:288,309,342,361,447,459`）。

**但角色链是"可表达"而非"被约束"**，三处缺口（均为实测/代码确认）：

1. **多步路径不校验衔接。** `_compile_pathway` 只检查「产物 ∈ 最后一步的 products」（`compile.py:624-635`），从不比较第 k 步 products 与第 k+1 步 reactants。我用一份构造数据（s1: A→B，s2: C→D，两条步骤各自守恒）实测：编译**成功**，`review` 三类全空，`s1.products=['B']` 与 `s2.reactants=['C']` 完全不接。这意味着"分步路径多个 TS"（设计 §5 L2）在 P 侧没有任何一致性护栏。
2. **不强制角色顺序。** 没有检查「路径第一个步骤的 reactants 必须是 active_species/dipolarophile」或「precursor 只能出现在 `origin` 层」。role 是声明式字符串，`checks.py:256-260` 只查它在枚举里。
3. **环加成判定是启发式。** 未显式给 `step_type`/`template_rule` 时，默认「路径的**最后一步**是环加成」（`compile.py:380-387`），于是 `[3+2]` 的"恰好两条新 σ 键"规则会打到最后一步上。分步路径里这通常不是环加成步。

### 2.3 `checks.py` 六类校验：各有几条真实现

| 设计 §4.3 要求 | 实现 | 行 | 性质 |
|---|---|---|---|
| 分子式 | 元素计数逐元素比对，差集写进 `divergent_pairs` | `:753-784` | **真实现** |
| 分子式（声明值核对） | 声明的 `formula` ≠ RDKit 计算值 | `:321-328` | 真实现 |
| 总电荷 | 两侧求和比对 | `:785-799` | **真实现** |
| 总电荷（声明值核对） | 声明的 `charge` ≠ RDKit 形式电荷 | `:275-291` | 真实现 |
| 多重度（物种级） | 电子数 − (mult−1) 必须为偶 | `:306-316` | **部分**：只查奇偶，不查电子总数是否守恒，不查 S²/开壳层风险 |
| 多重度（步骤级） | 两侧未成对电子**奇偶**比对 | `:800-814` | 部分：同上，奇偶通过即放过 |
| 映射唯一性（分子内） | 重复 map 号 → 报错 | `:187-198` | **真实现** |
| 映射唯一性（步骤两侧） | 同一侧重复 map / 重复键 | `:431-477` | 真实现 |
| 映射一致性 | mapped_smiles 去图后必须等于 smiles | `:353-366` | 真实现 |
| 映射缺失 / 两套映射不等 | 缺 map、两侧 map 集合不等 | `:346-352,512-533` | 真实现 |
| 键级变化 | `change_order` 必须两侧都在且阶真的变了 | `:699-723` | **真实现** |
| 键变化（form/break） | form 前不得已存在、break 后不得仍存在、order 与产物侧一致 | `:639-698` | 真实现 |
| 键编辑推导 | 未给 `bond_edits` 时从共享映射空间推导 form/break/change_order | `:501-584` | 真实现 |
| 可变数量键编辑 | `bond_edits_per_step=None` 的模板接受任意条；`[3+2]` 固定 2 | `templates.py:33-39`、`checks.py:725-739` | **真实现** |
| 环加成 σ 键 | 新键 order 必须 ≈1.0 | `:740-749` | 真实现 |

注：氢原子是**隐式**的、不进原子映射空间，所以 H 迁移只能被"分子式守恒"间接抓住（我构造的烯醇化用例正是靠这条通过的）。这是 RDKit 方案的固有限制，不是 bug，但 M1 的质子转移步骤需要显式 H 或额外规则。

### 2.4 `templates.py` 是否终于读了 `config/mechanism_templates.yaml`

**是，而且此前"无任何代码读取"的结论现在只对 V4 成立。** `templates.py:77-94` 直接 `yaml.safe_load` 该文件，路径由 `default_templates_path()`（`:73-74`）从 `repo_root()/config/mechanism_templates.yaml`（`:29,67-70`）推出；`load_template`（`:97-106`）按 key 取；`resolve_template`（`:171-184`）还支持内联 mapping 与单独文件路径。

- 文件确实存在且含 `mechanisms:`（`config/mechanism_templates.yaml:1-`，含 `[4+3]` 等多套模板）。
- `[3+2]` 的"两条新 σ 键"是 V5 **本地**规则（`templates.py:33-39`），不来自 YAML —— 这是有意的分层（`:10-12` 写明了）。
- 全仓 grep `mechanism_templates` 只有 `templates.py` 与 CLI help 文本命中，说明 V4 S0 仍然没读它；V5 是唯一读者。

### 2.5 `peb_inputs.py` 做什么、是否调用 `resolve_peb_forming_bonds`

- 作用：把 graph 某一步的 `form` 键（1-based map 号）落到真实 product-XYZ 下标，产出 `peb_inputs.v1` payload（`PEB_INPUTS_SCHEMA` `:31`）。
- **确实调用** `rph_core.utils.atom_mapping.resolve_peb_forming_bonds(...)`（`:96-101`），异常包成 `PebInputError`（`:102-105`），并把解析出的 map-space 键集与 graph 声明**逐对比对**，不一致就拒绝猜（`:107-112`）。
- 输出含 `forming_bonds_map_space / _product_smiles / _product_xyz_0based / _product_xyz_1based / confidence / index_spaces / resolver_sidecars / qc_calls: 0`（`:115-144`）。
- **缺口**：这是 P 侧唯一"接真实世界"的接口，但它**没有生产调用方** —— `grep "build_peb_inputs("` 只命中 `tests/test_v5_mechanism.py:659,695,714`。CLI 没有 `peb` 子命令，`planning` 也不消费它；而 `plan_jobs` 照样为 L2/L3 生成 `peb_scan` obligation（`profiles.py:104,116`）。也就是说 **"PEB 初猜从哪来"在 M0 里是悬空的**。

### 2.6 `models.py` 字段清单

| 类 | 行 | 字段 |
|---|---|---|
| `BondEdit` (frozen) | `:30-80` | `op, a, b, order=None, a_smiles_idx, b_smiles_idx, a_xyz_idx, b_xyz_idx`；`__post_init__` 校 op/自环/正整数（`:57-63`）；`pair` 归一化（`:65-68`）；`to_graph_dict`（`:70-80`） |
| `CompiledSpecies` | `:83-121` | `species_id, declared_id, role, smiles, mapped_smiles, canonical_smiles, canonical_no_stereo, formula, charge, multiplicity, stereo_defined, identity_hash, origin, element_counts, mol, mapped_mol, map_to_index, index_to_map` |
| `CompiledStep` | `:124-154` | `step_id, pathway_id, reactants, products, bond_edits, transition_state_id, template_rule, step_type, derivation("explicit"/"derived"), review_status`；`forming_bonds` 属性（`:139-141`）；`to_graph_dict` 额外写 `atom_map_pairs`（`:150`） |
| `CompiledPathway` | `:157-176` | `pathway_id, kind, product_species_id, step_ids, endpoint_basis, review_status` |
| `SpeciesProvenance` | `:179-192` | `declared_id, source_rows, approved_edit_ids`（非哈希区） |

`identity_hash` 规则：`sha256:` + `hash_json({canonical_smiles, charge, multiplicity})`（`checks.py:213-214`），所以物种身份不含来源行、不含标签 —— 符合设计 §3"单物种键由标准化立体结构、电荷和自旋确定"。

---

## 3. C 线 `rph_core/v5/planning/`

### 3.1 `obligations.py`：`plan_jobs` 是否真的展开

入口 `plan_jobs(graph, profile)`（`:732-738`）→ `_Planner.plan()`（`:569-707`），三段式：

1. **物种相**（`:599-622`）：对每个 role ∈ `minimum_roles` 的物种，串起该 level 的 `minimum_jobs`（依赖链自动 `depends_on` 前一个），再补 `minimum_single_points`（依赖 `minimum_single_point_dep` 指向的那一环）。
2. **路径/边相**（`:624-684`）：对每条 approved pathway 的**每个** step：先出 `edge_jobs`（PEB/PATH 初猜），再出边绑定的 TS 链 `ts_opt → frequency → irc`（`_emit_edge_ts_chain:519-567`），再出同几何 SP。
3. **孤儿 TS 相**（`:686-704`）：声明为 ts 但没绑到任何已批步骤的物种，出 `ts_opt → frequency`（**剔除 irc**，`:698` 有理由注释）。

确定性/缓存：`_cache_key`（`:265-300`）把 `graph.{graph_id,content_hash,reaction_type}`、level、profile_id、job_type、job_spec、job 参数、units、engine_version、物种身份、步骤身份全部纳入，`job_key = hash_json(cache_key)`（`:419`）。测试 `tests/test_v5_planning.py:286` 断言两次 plan 逐字节一致。

**R/INT/TS/P 怎么表达：**

- **R**：`precursor` / `active_species` / `dipolarophile` 三个角色在 `always_planned_roles`（`:597`）里，无条件规划；obligation 带 `species_id` 与 `role`。
- **INT**：`intermediate` / `complex` 只在 `approved_species`（被某条已批步骤引用，`:588-596`）时才规划。
- **TS**：两种形态——① graph 显式给了 `transition_state_id` 且 role=`ts`，则复用该 species（`:627-628`）；② 没给（`[3+2]` 的常态，TS 由 S2 产出），则生成 `species_id=None, step_id=<step>, role="ts"` 的**步骤绑定**链（`_emit:423-427`，注释在 `:18-22`）。测试 `tests/test_v5_planning.py:965` 覆盖这种无 TS 物种的形态。
- **P**：`product` / `byproduct` 角色，同样走物种相（需被已批路径引用）。

产物规模（`tests/test_v5_planning.py:186-206`，fixture 6 物种 / 3 step）：L2 = 6 geometry_opt + 9 freq + 18 SP + 3 ts_opt + 3 irc + 3 peb_scan = 42 条；L1 = 27 条；L4 = 2 条（1 conformer_search + 1 SP，只规划唯一 active_species）。

**缺口：**

- 不记录化学计量系数。obligation 只有 `reactants: [id...]` 与 `products`（`:483-485`），没有 νᵢ。设计 §5 要求的 `E_ref = Σ νᵢ E(Rᵢ)`（`RPH_V5_STAGE1_DEVELOPMENT_PLAN.md:87`）在契约里**无从计算**（同一物种出现两次时也去重成一次，`:95-103`）。
- 不生成前络合物（pre-complex）资产，只有 species role=`complex` 能被声明。
- 无跨级依赖：L3 的 `single_point`（`profiles.py:99`）不指向任何 L2 几何，`_validate_dependencies`（`:709-729`）只看同一批 obligations 内。
- 跨路径共享的 step 只规划一次，`pathway_id` 取首次出现者（`:303-326` 的 `seen` 去重），对 F 的分路径计数有影响。

### 3.2 `profiles.py`：L1–L4 定义、来源、一几何多 SP

**四档都定义了。** 算法计划在 `_LEVEL_JOB_PLAN`（`:80-133`）：

| Level | minimum_jobs | minimum_single_points | ts_jobs | ts_single_points | edge_jobs |
|---|---|---|---|---|---|
| L4 | `conformer_search` | `single_point`（scope=`ranked_retained_conformers`） | — | — | — |
| L3 | `single_point` | — | `ts_opt, frequency` | `single_point` | `peb_scan` |
| L2 | `geometry_opt, frequency` | `single_point, single_point_bridge` | `ts_opt, frequency, irc` | `single_point, single_point_bridge` | `peb_scan` |
| L1 | `geometry_opt, frequency` | `single_point` | `ts_opt, frequency` | `single_point` | — |

**方法/基组是读配置的，算法计划是硬编码的 —— 二者分离得很干净：**

- 读配置：`V5TheoryProfile.from_config`（`:306-437`）强制 `config["v5"]` 存在（`:315-319`）、`v5.levels.<L>.profile_id` 非空（`:326-330`）、`jobs` 至少一个 spec（`:331-335`）、每个 spec 必须有 `task`（`:510-514`）；任何方法名、基组、route、solvent、max_cycles、grid、scf 全部从 `jobs.<name>` 取（`:367-428`）。
- 硬编码：`_LEVEL_JOB_PLAN` 里"某物种在 L2 要 Opt+Freq+SP、TS 要 OptTS+Freq+IRC"这类**算法决策**写死在 Python。改协议（比如 L2 不要 IRC）必须改代码，`config/defaults.yaml` 改不动。
- `resolved` 字段与 V4 风格对齐：`geometry_method/geometry_basis/route_minimum/route_ts/frequency_*/sp_*/bridge_sp_*/solvent/solvent_model`（`:415-431` 与 `to_dict:469-491`），但**不复用** `FidelityProfile`（`profiles.py:4-7` 明确独立）。

**一几何多 SP（r²SCAN-3c + ωB97X-3c）能不能表达：能，且已经配好、已经规划出来。**
`config/defaults.yaml:932-1003` 的 L2 段同时有 `jobs.single_point`（`method: r2SCAN-3c`，`:947-955`）与 `jobs.single_point_bridge`（`label: bridge_wb97x_3c, method: wB97X-3c`，`:975-983`）；`obligations.py:613-622` 让两个 SP 的 `depends_on` 都指向同一个 `species_base_job`（即 `geometry_opt`，`minimum_single_point_dep="geometry_opt"`）；TS 侧同理（`:553-564` 都以 `ts_opt` 为 base）。测试数字对得上：L2 的 `single_point` 计数 18 = 6 个极小点 + 3 个 TS，各 2 发（`tests/test_v5_planning.py:194-203`）。

**但只有"依赖指向同一 id"，没有任何"同一几何"的断言**，也没有把 `E(r2SCAN-3c) − E(wB97X-3c)` 落成字段（`_job_type_for_spec:203-204` 把两者都归成 `job_type="single_point"`，靠 `job_spec`/`label` 区分）。

**小不一致**：`contracts.py:104` 的 `LEVEL_DESCRIPTIONS["L4"]` 写 "precursor/active-species conformers"，但 `profiles.py:81-84` 的 L4 `minimum_roles` 只有 `active_species`，`config/defaults.yaml:854-861` 的 description 也写 "precursor/active-species"。实测 L4 只出 1 条 conformer_search（`tests/test_v5_planning.py:188`、`:243` 明确断言 "L4 is active_species conformers only"）→ **以代码与测试为准，L4 不做前体构象**，两处文字描述需要收回。

### 3.3 `runner.py`：`run_pending` 到底干了什么

**纯 dry-run + 一个只 stat 文件的骨架；没有真实 QC 分发路径；不调用 `qc_jobs.py`。**

- `EXECUTOR_KINDS = ("dry_run","real","real_skeleton")`（`:41`）；`_resolve_executor`（`:70-90`）把 `"real"` 归一成 `"real_skeleton"`，并收集 `executables` 映射。
- `_execute_skeleton`（`:103-138`）：
  - 注入失败 → `failed`（`:108-115`，这是测试用的故障注入，不是真实执行）；
  - `kind=="dry_run"` → 直接 `{"status":"done"}`（`:116-117`）；
  - `kind=="real_skeleton"` → 取 `executables[engine]`，缺配置→`failed: executable_not_configured`；路径不存在→`failed: executable_not_found`；都存在→`{"status":"skipped", "skeleton": True}`（`:118-138`）。**从不 `subprocess`、从不 `qc_jobs`。**
- 全仓 `rph_core/v5/` grep `qc_jobs`/`subprocess`/`Popen`：**零命中**（只有 CLI 注释里的 "subprocess/CLI" 字样）。
- 真正干了的事：`JobStore` 建表（`:238-239`）、`store.ensure`（`:258`）、幂等复用（`:280-289`）、失败保留旧资产（`:293-345`）、有界重试（`:350-365`）、写 `qc_asset.v1.json`（`:448-457`）、写 `run_manifest.v1.json`（`:464-489`）、返回 summary（`:491-509`）。
- 资源准入：`resolve_resources`（`profiles.py:532-572`）算 `effective_workers = min(max_workers, cores//cores_per_worker, mem//mem_per_worker)`，主循环按 `width` 切片（`:254-256`）—— 但**批次是串行 for 循环**，没有任何并发；当前 L2 配置 `cores_per_worker=20, total_cores=20` 时 width=1，逻辑等价。`resolve_resources(resources)` 在 `:232` 调用时**没传 config**，靠 `load_config()` 重新读默认值。
- **`resume` 是装饰性的**：签名收了（`:172`），只写进返回值（`:503`），行为上没有任何分支。幂等复用是**无条件**的（`:278-289` 注释明说 "reused even without --resume"）。`rph-c resume` 与 `rph-c run --resume` 与普通 `run` 的差别只有 summary 里的 `command` 字段（`cli.py:137`）。
- **`missing` / `superseded` 两种状态从不产出**：`build_asset` 只被喂 `done/failed/skipped`（`runner.py:309,396,413`），`STATUSES`（`contracts.py:136-144`）里另外两个只在 validator 里被读（`assets.py:923-954`）。

### 3.4 `store.py`：SQLite 队列/租约/幂等/重试

- 库：标准库 `sqlite3`，文件 `job_state.sqlite`（`contracts.py:71`，`runner.py:190`），WAL + `synchronous=NORMAL`（`store.py:115-118`）。
- schema（`:25-63`）：`meta(key,value)` 存 `schema_version=job_state.v1`（`:121-125`）；`jobs`（PK `job_key`，含 `obligation_id/level/profile_id/job_type/species_id/role/step_id/pathway_id/payload_hash/status/attempts/max_attempts/lease_owner/lease_expires_utc/asset_id/last_error/created_utc/updated_utc`）；`job_attempts`（自增 id + `job_key/attempt_no/status/asset_id/error/created_utc`）+ 两个索引。
- 幂等：`ensure` 是 `INSERT OR IGNORE`（`:200-228`），PK 唯一 → 同一 `job_key` 不会重复入队。
- 租约：`acquire` 用**单条 UPDATE … WHERE** 原子抢占（`:238-253`），条件为 `status != 'running' OR lease_owner IS NULL OR lease_expires_utc IS NULL OR lease_expires_utc < now`；`rowcount == 1` 才算拿到（`:255`）。过期租约可以被抢（测试 `tests/test_v5_planning.py:836` 断言这点）。
- 重试：`attempts` 在 `acquire` 里自增（`:241`），`record_attempt` 每次插一条（`:265-281`），主循环 `for retry_index in range(max_attempts)`（`runner.py:350`），`max_attempts` 来自 `v5.resources.max_attempts`（`config/defaults.yaml:832`，当前 2）。
- 可用输出保护：`mark_failed(preserve_asset_id=…)` 把行写回 `status='done'` 并保留旧 `asset_id`（`:332-338`），对应"S4 失败不得覆盖可用 S3"。
- 缺：没有断点心跳；崩溃后靠租约过期兜底（可接受，但不是 `stale_recovery.py` 那套）。

### 3.5 `assets.py`：`qc_asset.v1.json` 的字段是否齐

字段齐全度对照设计 §3.2：`asset_id / job_key / obligation_id / run_id / species_id / step_id / conformer_id / profile_id / level / job_type / job_spec / job_spec_options / role / status / geometry_sha256 / engine / engine_version / units / files / energy / evidence / error / created_utc / attempt`（`build_asset:515-545`），文件级 `kind/path/sha256/role`（`_files_for:451-476`）。结构上 `contracts.validate_qc_asset` 必过。

**但"值"几乎全是合成：**

| 字段 | 怎么来的 | 行 |
|---|---|---|
| `geometry_sha256` | `stable_sha256(job_key, salt="geometry")`，与任何几何无关 | `:530`、`:146-147` |
| `files[].sha256` | `stable_sha256(job_key, salt="file:<kind>")` | `:472` |
| `files[].path` | `assets/<asset_id>/opt.xyz` 之类；**文件本体不写盘**（只有 TS 的 `refinement_manifest` 例外） | `:467`、`:618-641` |
| `energy.hartree` | `atom_count × (-37.5 + hash 扰动) + role_offset + jitter + method_jitter` | `:110-136` |
| `frequencies_cm1` | 由 `job_key` 派生的 3 个正频（TS 再加 1 个负频） | `:150-159` |
| `charges / bond_orders / homo_lumo` | 全部由 `job_key` 位运算/取模 | `:288-318` |
| `irc_endpoints` | 直接拿 `step.reactants[0]` / `products[0]` 冒充端点 | `:321-327`、`:369-381` |
| `forming_bonds / distances / center_angle` | map 号对原子数取模（`% count`）后当 XYZ 下标用 | `:188-256`、`:424-429` |
| `refinement_manifest.v1.json` | **真的写盘**，但内容也是合成（`fidelity: "v5_stage1_dry_run"`） | `:549-641` |

两个值得记的细节：① `_clamped_atoms/_clamped_bonds` 用 `% count` 静默回绕（`:222-256`），所以 graph 里 7 号原子在一个 6 原子物种上会变成 1 号，**看不出是错的**；② 角色能量偏移让双分子参考的每原子项部分抵消（`:68-79`、docstring `:9-23` 有推导），这是刻意的"合成但物理可比"设计，用来喂 F3 的能垒。

校验器质量本身是真的（`validate_asset_file:839-981`：单位必须 hartree/angstrom `:797-817`、done 资产必须有能量 `:826-836`、频率虚频计数必须匹配角色 `:759-794`、IRC 端点必须跨两侧 `:720-756`、superseded 必须指向 done `:922-939`、failed 不得覆盖 done `:941-954`、同键不得有两条 done `:956-972`）。**但它没有接进 `run_pending`** —— 调用点只有 `planning/api.py:42-53` 的 `validate_assets()`，跑了 dry-run 不会自检。

---

## 4. CLI

| 入口 | 形态 | 参数 | 是否真调模块 |
|---|---|---|---|
| `bin/rph-p` | 18 行薄壳，`sys.path.insert(repo_root)` 后 `from ...mechanism.cli import main`（`bin/rph-p:12-18`） | `compile --candidates --edits --template --out --revision --json`（`mechanism/cli.py:36-71`） | 是：`api.load_candidates → api.load_approved_edits → api.compile_graph → api.write_graph`（`:74-79`）；退出码 0/2（`:80-92`） |
| `bin/rph-c` | 17 行薄壳（`bin/rph-c:11-17`） | `plan --graph --level {L4..L1} --out --json --config`；`run/resume --graph --obligations --out --dry-run --resources --json --config`（`planning/cli.py:170-204`） | 是：`api.load_profile → api.plan_jobs`（`:92-108`）；`api.run_pending`（`:128-135`）；退出码 0/2/3（`:22-24,139-141,210-217`） |

**一个会咬人的行为差异**：`_run_common` 里 `executor = {"kind":"dry_run"} if args.dry_run else {"kind":"real"}`（`planning/cli.py:127`），而 `--dry-run` 是 `store_true`（默认 False）。所以：

- `rph-c run --graph … --obligations … --out D`（不打 `--dry-run`，最自然的用法）→ `kind="real"` → `real_skeleton` → CLI **没有**任何传 `executables` 的参数（`_add_run_arguments:152-167`）→ `executable_not_configured` → **每条 obligation 都记成 failed**。
- 但 `--dry-run` 的 help 文本写 "dry-run executor (default; no QC process is ever launched)"（`:156-160`），`AGENTS.md` 的 V5 段也写 "`run_pending` defaults to a dry-run executor"。**API 层确实默认 dry-run（`executor=None`），CLI 层不默认。** 要么把 console_script 默认改成 dry_run，要么把 help 改准，M1 之前至少别让人踩。

`rph-c` 没有 `validate` 子命令（`api.validate_assets` 只能库内调用）；`rph-p` 没有 `peb` 子命令（`build_peb_inputs` 因此没有命令行入口）。

---

## 5. 与设计文档 §3–§5 的差距

设计文档 = `docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`（§3 共同接口 / §4 P / §5 C），契约补充 = `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md` §3。

### §3 共同接口

| 文档要求 | 代码 | 差距 |
|---|---|---|
| 四份资产独立版本化（`PLAN:52`） | ✅ 四套 `schema_version` | 但 `folds.v1` 的导出常量名与定义名不一致（`contracts.py:54` vs `:728`） |
| `reaction_graph` 的 species 元素含 `provenance` 字段（`CONTRACT:92-94`） | ❌ 未实现 | 来源行/编辑 id/备注全部**上移**到顶层 `provenance`（`provenance.py:1-18` 是有意设计，但文档没同步）；validator 也不要求 |
| `qc_asset` 元素含 `conformer_id`（`CONTRACT:158-159`） | ✅ `assets.py:522` | 只有 conformer_search 会给 `conf_0001`（`obligations.py:501`），其余为 null |
| `obligations` 含 `expected_artifacts/depends_on/priority`（`CONTRACT:220-224`） | ✅ `obligations.py:473-479` | `obligations.v1.json` **没有契约 validator** |
| `read_assets` / `validate_assets` 公开 API（`CONTRACT:213-216`） | ✅ `planning/api.py:36-53` | 无 CLI 入口 |
| `run_manifest.v1.json` | ✅ `runner.py:464-489` | 无 schema 常量、无 validator；不校验"R/INT/TS/P 逐个核销" |
| CLI 退出码 0/2/3 | ✅ | `rph-p` 只有 0/2（合理，P 无"部分失败"） |

### §4 Agent P

| 文档要求 | 代码 | 差距 |
|---|---|---|
| `compile_graph(...)` 维持角色链（`PLAN:69`） | ✅ 可表达 | 角色链**不被校验**（§2.2） |
| 未守恒结构对排入核对清单（`PLAN:69`） | ✅ `unresolved/divergent_pairs` | — |
| 立体/区域/替代/副反应区分路径类型（`PLAN:70`） | ✅ `PATHWAY_KINDS` + 人工声明 `kind` | **无任何自动判定**：kind 全靠 `approved_edits` 写死，代码不比对立体/区域差异 |
| 显式产物优先，dr/major-minor/自动翻面不得确认分支（`PLAN:70`） | ✅ `compile.py:553-570,637-656,719-729` | — |
| 允许同一产物多条机理（`PLAN:70`） | ✅ 按 pathway_id 独立编译 | — |
| 检查分子式/总电荷/电子态/映射唯一性/成键前后/键级变化（`PLAN:71`） | ✅（电子态仅奇偶） | 电子态 = 多重度奇偶，不是真正的电子态/自旋通道（§2.3） |
| 任意边接受可变数量键编辑（`PLAN:71`） | ✅ `bond_edits_per_step=None` | `[3+2]` 强制 2；且默认"最后一步=环加成"启发式可能误触（`compile.py:380-387`） |
| 映射号/SMILES 下标/XYZ 下标独立保存（`PLAN:71`） | ⚠️ 字段有（`models.py:51-55`） | `a_xyz_idx/b_xyz_idx` 只在 `peb_inputs` 里产出，**从不回写 graph**；graph 里恒为 `None` |
| 生成 PEB 输入前调用 `resolve_peb_forming_bonds`（`PLAN:71`） | ✅ `peb_inputs.py:96` | 但生产路径无人调用；契约里没有"PEB 输入"这一产物 |
| 不同中间体时提新 revision、保留旧图与旧证据（`PLAN:72`） | ⚠️ `revision` 字段存在（`compile.py:809-810`），并进 graph_id | **无新旧图对比/迁移/保留逻辑**；同一 source_row 两版只能靠人工另存目录 |
| 验收 #3 / #31 / #24–28 / #33–34（`PLAN:74`） | ✅ 测试覆盖 | `tests/test_v5_mechanism.py:219,288,242,309`；fixture 见 `tests/v5_fixtures/mechanism/` |
| 改条件/标签后内容哈希不变（`PLAN:74`） | ⚠️ 仅编译器输出层面成立 | 契约层不保证；嵌套 `review_status` 会改哈希（§1.3） |

### §5 Agent C

| 文档要求 | 代码 | 差距 |
|---|---|---|
| `plan_jobs` / `run_pending`（`PLAN:87`） | ✅ 都有 | `run_pending` 是 dry-run + 骨架 |
| 先物种、再每路径每基元步骤（`PLAN:87`） | ✅ 三阶段 | — |
| 复用 `v4_orchestrator` 变体遍历、`censo_lite_runtime`、`peb_scanner`、`RefinementEngine`、`FidelityProfile`、`qc_jobs`、`V4Checkpoint`（`PLAN:78`） | ❌ **一项都没复用** | C 是全新重写：自己算资源、自己写台账、自己合成资产。V4 的 S1–S4 执行栈完全没接线 |
| `E_ref = Σ νᵢE(Rᵢ)`、前络合物另记（`PLAN:87`） | ❌ | obligations 无 νᵢ、无 pre-complex 资产（§3.1） |
| 分步反应输出局部势垒与相对共同起点能量（`PLAN:87`） | ❌ | C 不产出任何能量；F3 侧才有 barrier 概念（`tests/test_v5_planning.py:1054` 显示 F 能读合成证据） |
| 模型默认气相（`PLAN:87`） | ⚠️ `reference_phase: gas`（`config:837`） | 但所有 job spec 都带 `solvent: acetone`（`config:865` 等）→ 记录的是气相参考+隐式溶剂，与"默认气相"表述需澄清 |
| 预登记可选 def2-TZVP、B97-3c 备选（`PLAN:82,85`） | ✅ `optional_jobs`（`config:884,1032`） | **可选作业从不被规划**：`plan()` 只读 `plan_data`，`optional_jobs` 仅进 profile 字典（`profiles.py:340-344`），`obligations.py` 不消费 |
| L3 补齐同口径反应物/中间体参考（`PLAN:83`） | ⚠️ 有 6 条 species SP（`test:194-203`） | 无 geometry 依赖、无与 L2 的引用关系 |
| 复用 `attempt_recorder`/`stale_recovery`/`superseded_archive`、结构级重试（`PLAN:89`） | ❌ | 自建 SQLite 台账；`superseded` 状态从不产出 |
| 资源同时限核数与内存（`PLAN:89`） | ✅ `resolve_resources:532-572` | 无真实内存实测/每核内存校验；批内串行 |
| `_write_run_manifest` 逐个核销 R/INT/TS/P（`PLAN:89`） | ⚠️ manifest 有 obligations/assets 列表 | **不校验完整性**：某物种缺 geometry_opt 也不会报 |
| 极小值/TS 虚频/IRC 端点分别验收（`PLAN:89`） | ✅ `assets.validate_asset_file` | 未接进 `run_pending`，dry-run 产物不自检 |
| 删一份波函数只重算需要它的作业（`PLAN:89`） | ❌ | 契约里没有波函数概念，cache key 粒度是 obligation |
| 先实测峰值/CPU 时/重试次数再估算全批（`PLAN:89`） | ❌ | 无任何实测数据；`resources` 是拍的（20 核/60GB） |

---

## 6. dry-run 的边界

**一、真算的接口（真代码路径，换成真实执行器后行为不变）**

- P 的全部化学：SMILES 解析、规范化、分子式/电荷/奇偶、映射唯一性、键编辑推导与一致性、模板规则（RDKit 真跑）。
- P 的模板读取：真的读 `config/mechanism_templates.yaml`。
- C 的规划：`plan_jobs` 的展开、依赖、`cache_key`/`job_key` 哈希、`profile_id`、资源算式。
- C 的台账：SQLite 建表、PK 幂等、原子租约、`job_attempts`、重试计数、可用输出保护。
- C 的资产**结构**校验逻辑：单位/能量/虚频/IRC 端点/superseded/重复 done 全部是真规则。
- CLI 参数解析与退出码。

**二、纯合成（换真实执行器会全部被替换）**

- `geometry_sha256`、`files[].sha256`、`files[].path` 指向的文件本体（除 TS 的 `refinement_manifest.v1.json` 真的落盘）。
- `energy.hartree`（`assets.py:110-136`）、`frequencies_cm1`（`:150-159`）、`charges`/`bond_orders`/`homo_lumo`（`:288-318`）。
- `irc_endpoints`（拿 reactants/products 的物种 id 冒充）、`forming_distances_angstrom`、`center_angle_degree`、`gradient_norm`。
- `conformer_search` 的 `n_conformers/n_retained/relative_energies_kcal`。
- `reaction_center_atoms/bonds` 的 `% count` 回绕结果。

**三、半真**

- `refinement_manifest.v1.json`：文件是真的、schema 是真的、`geometry_hash` 是假的，`fidelity` 字段自曝 `"v5_stage1_dry_run"`（`assets.py:611`）。
- `evidence.endpoint_ok/identity_ok/ts_mode_valid`：字段与语义按契约写，值由构造保证（因为端点直接取自 graph，当然"匹配"）。

**四、不会产生**

- `status: missing` / `status: superseded`（`runner.py` 只产 done/failed/skipped）。
- 任何引擎输出、波函数、日志正文；`files[].log` 指向的 `job.log` 不存在。
- 真实失败分类（虚频数不符、IRC 未收敛、SCF 不收敛、对称性破缺）。

**五、因此 M0 能证明什么、不能证明什么**

- 能证明：契约形状、plan 的完备性/确定性、台账的幂等与租约、F/T 在"契约正确但数值伪造"的资产上能跑通。
- 不能证明：任一化学数值、真实调度可行性、失败恢复路径、F 的特征在真实输出上可算。

---

## 7. 距离「M1 首批真算」还差什么（5 条）

1. **执行器**：`runner.py` 里没有任何 `qc_jobs` 调用点，`real_skeleton` 只 `exists()`，CLI 连可执行文件都传不进去。M1 需要在 `_execute_skeleton` 位置接 `qc_jobs.run_optimization/run_frequency/run_single_point` + 输入渲染（route/solvent/grid/nprocs/maxcore 从 `job_options`）+ 输出解析，并把 `qc_asset` 的 `energy/frequencies/geometry_sha256` 改成从真实文件算。
2. **几何与证据的真值链**：现在 `geometry_sha256`/`files`/`energy` 全由 `job_key` 派生，且 `files` 从不落盘。M1 必须先有 O 号几何（P 的 `peb_inputs` 产出 XYZ），再由真实 XYZ 算哈希、由 `.out` 解析能量与虚频；同时把 `validate_asset_file` 接进 `run_pending` 自检（现在无人调用）。
3. **PEB 链路接线**：`build_peb_inputs` 只有测试在调，CLI 无子命令，`planning` 也不消费，而 `plan_jobs` 照旧生成 `peb_scan` obligation。"初猜几何从哪来"是 M1 第一个会卡住的地方。
4. **契约补三样**：① obligation 记化学计量 νᵢ（否则 `E_ref` 算不出）；② 跨级依赖（L3/L1 的 SP 要指向 L2/L3 的几何）；③ `missing`/`superseded` 的真正产出路径与 `run_manifest` 的 R/INT/TS/P 核销校验。顺带修掉 `SCHEMA_FOLD_ASSIGNMENTS` 的 `__all__` 悬空名。
5. **P 的链约束**：多步路径要校验 `step[k].products == step[k+1].reactants`（当前不校验，实测可编译出断开的两步路径），并把"哪一步是环加成"从"最后一步"启发式改成显式声明；否则分步路径的真算结果在语义上不可信。

---

## 附录 A：本次直接验证过的实验（只读）

| 实验 | 结果 |
|---|---|
| `.venv/bin/python -m pytest` 六个 V5 测试文件 | **147 passed in 34.35s**（依赖未提交的 contracts 补丁） |
| `python -m pytest`（系统解释器） | `test_v5_m0_integration` 收集失败：`ModuleNotFoundError: No module named 'sklearn'` → 必须用 `.venv` |
| 哈希不变性：顶层 provenance/created_utc 改动 | 哈希**不变** ✅ |
| 哈希不变性：顶层加 yield/conditions | 哈希**改变**（仅因编译器从不写这些键才"安全"） |
| 哈希不变性：嵌套 `review_status`/`endpoint_basis` | 哈希**改变**，`graph_id` 同变 ❌ |
| 路径连续性：s1(A→B)、s2(C→D) 同路径 | **编译成功**，`review` 全空 ❌ |
| HEAD 版 `ensure_relative_path("C:/abs/path.xyz")` | **接受**该路径 → 已提交测试 `test_v5_contracts.py:177` 在 POSIX 上失败 |
| 当前工作区版同调用 | 正确抛 `ContractError` |
| `from rph_core.v5.contracts import *` | `AttributeError: … 'SCHEMA_FOLD_ASSIGNMENTS'` ❌ |

## 附录 B：未核实项

- `rph_features/`、`rph_ml/` 的**内部实现质量**（我只用到它们的接口名与 M0 测试结果，未逐行审计；本次任务范围是契约+P+C）。
- 真实 ORCA 可用性、`config/defaults.yaml` 里 2026-11 的主机路径改动（`/opt/orca-6.1.1`、`/opt/xtb-6.7.1`、60GB/20 核）是否与本机一致 —— 未连网、未执行任何引擎。
- `.v5_probe/m40/` 下的真实 ORCA 产物来源与用途（看起来是 `ORCA_METHOD_PROBE.md` 的产物，不属于本次审计范围）。
- M1 的真实耗时/内存，本仓库目前没有任何实测数据。
