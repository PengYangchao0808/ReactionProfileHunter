# V5 Stage-1 现状复核（提交 `aae6cac` 之后）

> 背景：我们此前四线审计（`P_gap.md` / `C_gap.md` / `F_gap.md` / `T_gap.md` / `V5_IMPACT_ASSESSMENT.md`）都基于一个前提——「V5 代码还不存在」。提交 `aae6cac feat(v5): implement stage-1 P/C/F/T pipeline with M0 integration`（79 文件 / +24,605 行）把这个前提推翻了。
> 本报告用新状态重对一遍，回答两个问题：**哪些是真实现、哪些还是壳；离 M1 首批真算还差什么。**
> 明细见 `V5_CORE_STATUS.md`（契约/P/C，454 行）与 `V5_FT_STATUS.md`（F/T，35691 字节）。日期：2026-12-01。

---

## 0　一句话结论

**骨架是真的，执行是壳的。** 契约、P 的图编译、C 的规划/台账、F 的解析器、T 的标签与基线都已落地且能跑（V5 测试 147 passed；T 已在真实工作簿上跑出 B0/B1）；但 C 的 `run_pending` 是纯 dry-run——`rph_core/v5/` 全包**没有一处 import `qc_jobs`**，资产里的几何哈希、能量、频率、电荷全部由 `job_key` 合成。所以现在**一个真值都产生不出来**。

---

## 1　状态总表

| 组件 | 规模 | 状态 | 关键证据 |
|---|---:|---|---|
| 契约 `contracts.py` | ~750 行 | **真实现**（dict + 手写 validator，非 Pydantic） | 8 个 schema、13 个文件名、列契约、缺失枚举；`content_hash` 剥离标签键 |
| P 图编译 `rph_core/v5/mechanism/` | — | **真实现** | 真编译 species/steps/pathways；六类化学校验；真读 `mechanism_templates.yaml` |
| C 规划/画像 `planning/` | 3,521 行 | **真实现** | `plan_jobs` 三阶段展开（L2 42 条 obligation）；L1–L4 四档读 `config/defaults.yaml` 的 `v5:` 段；一几何双 SP 可表达 |
| C 台账 `store.py` | 350 行 | **真实现** | SQLite `job_state.sqlite`、单写者租约、`max_attempts` 重试 |
| C 执行 `runner.py` | 518 行 | **壳** | `_execute_skeleton`：dry-run 直接返回 done，real_skeleton 只 `Path.exists()`，从不启进程 |
| F 特征 `rph_features/` | 5,166 行 | **真解析器 + 假输入** | 解析/换算/校验真实现；但只认 M0 的 `qc_asset.v1.json`，不读 V4 manifest |
| T 训练 `rph_ml/` | 4,502 行 | **真实现（B0/B1 可跑真数）** | 真实工作簿：50 观测 / 41 可训练 / 5 折；B0 MAE 18.11 pp、B1 21.37 pp |
| CLI `bin/rph-p/-c/-f/-t` | — | **薄壳可跑** | 参数齐；`rph-c run` 默认走 real_skeleton（见 §2.5） |
| V5 测试 | 5,481 行 | **147 passed** | 依赖工作树 6 行未提交改动（见 §2.6） |

---

## 2　五条"真与壳"的分界

### 2.1　资产是合成的，而且不带标记

`planning/assets.py` 里 `geometry_sha256`、`files[].sha256`、`energy.hartree`、`frequencies_cm1` 全部由 `job_key` 派生；`files` 指向的路径**从不落盘**。更麻烦的是资产**没有 `synthetic` / `dry_run` 标记**——下游 F/T 无法区分。

后果：`V5_FT_STATUS.md` 实测 M0 里 F1 的 13/13 个 `ok` 全是合成值，B2/B3 的 OOF 也建立在合成证据上。

### 2.2　F 只认 `qc_asset`，不读 V4 manifest

`rph_features` 全仓对 `S1_ConfSearch` / `S3_LowLevel` / `S4_HighLevel` / `manifest.json` 的引用为 **0**。V4 已经跑出来的 181 个真实 ORCA 输出的能量与轨道，F 一个都没接。

→ 要么在 C 侧写一个「V4 manifest → qc_asset」适配器（推荐），要么给 F 加一层 manifest 读取。两条都还没做。

### 2.3　电荷/键级目前没有真值来源

- `orca_input_renderer.py:69` 把 `nopop miniprint` 硬编码进每条路由 → 181/181 输入含 `nopop`，0/362 输出有 Mulliken/Loewdin/Hirshfeld/Mayer。
- F 的电荷解析器是 **Gaussian fchk / NBO 形状**（`charge.py:206-327`），**没有 ORCA Mulliken/Loewdin 解析器**。
- 所以这两类特征在真实数据上只能 `missing`；M0 里的值是合成的。

三条路必须选一条：① 打开 ORCA 打印并补解析器；② `.gbw → orca_2mkl → molden → Multiwfn`；③ 正式从特征目录删掉这两列。**不能维持「M0 合成、M1 静默缺失」。**

### 2.4　F→T 的身份桥不存在

- F 的 `entity_id` 是 graph 的 `sp_*`；
- T 的 `substrate_id` 是 `sub_<SMILES hash>`；
- `observations.pathway_id` 恒为 `None`（`rph_ml/observations.py:190`）。

M0 demo 与集成测试靠**手工注入** `pathway_id` 才让 join 上。真实数据上 B2/B3 跑不出 OOF，F1/F1+F2/+F3/+F4 的消融也不会有数字。

### 2.5　`rph-c run` 的默认路径会让每条义务都失败

`planning/cli.py:127`：`executor = {"kind": "dry_run"} if args.dry_run else {"kind": "real"}`——即**不打 `--dry-run` 就走 real_skeleton**，而帮助文本（`:159`）写着「dry-run 是默认」。同时 CLI 没有传可执行文件的参数，`executables` 恒为空 → 每条 obligation 记 `executable_not_configured` → 全 failed。

最自然的用法产出一份"全失败"的 run manifest，这是 M1 之前必须修的。

### 2.6　那 6 行未提交改动是必需的

`tests/test_v5_contracts.py:177` 早就断言 `ensure_relative_path("C:/abs/path.xyz")` 必须抛错；而 HEAD 的实现在 POSIX 上会**接受**它（`Path("C:/...").is_absolute()` 在 Linux 返回 `False`）。工作树那 6 行加的盘符守卫正是补这个洞。

**也就是说，提交 `aae6cac` 自带的「147 passed」只在 Windows 检出成立；Linux 上必须先合这 6 行。** 建议尽快提交。

---

## 3　旧评估里作废的结论

| 旧结论 | 新状态 |
|---|---|
| 「V5 代码不存在，要新写 8.2k–12.6k 行」 | **作废**：已落地 17,110 行（`rph_core/v5` 7,442 + `rph_features` 5,166 + `rph_ml` 4,502） |
| 「`config/mechanism_templates.yaml` 无人读取」 | **作废**：`mechanism/templates.py:77-106` 真的 `yaml.safe_load` 它 |
| 「`sqlite3` 零命中，义务图要从零写」 | **作废**：`store.py` 已有 SQLite 台账 + 租约 + 重试 |
| 「`plan_jobs`/`run_pending` 无对标物」 | **部分作废**：规划与台账有了，执行器仍是壳 |
| 「S1 温度布居截断要改」 | **已改**：`v5.planning.conformer.retention_rule = electronic_energy_only` |
| 「C 要新建 L1–L4 四档」 | **已做**：`config/defaults.yaml` 的 `v5.levels` 四档齐，方法读配置 |

仍然成立的旧结论：`nopop` 导致无电荷/键级；V4 的恢复粒度是阶段级；`_source_data` 内嵌整行；工作簿无原子映射，`approved_edits` 需人工提供。

> **契约继承的量化口径**（见 [`V5_FT_STATUS.md`](V5_FT_STATUS.md) §3）：V4_ML_CONTRACT 的 34 列基线在 V5 里**语义可映射约 10/34、原名继承 0/34**；`FeatureSpec` 的 10 个字段只剩 4 个（`schema_signature` / `nan_policy` 在 `rph_ml` 全仓零命中）；缺失枚举从 4 个扩到 38 个 + `status`，但降级语义丢了。

---

## 4　M1 首批真算还差什么（合并两线，按依赖排序）

1. **接真实执行**：`run_pending` 必须改走 `rph_core/utils/qc_jobs.py`，并把真实几何/能量/频率回填资产；`files` 必须落盘。（C 线，总闸）
2. **修 `rph-c run` 默认路径**：默认应是 dry-run，或显式要求 `--executor real --executable ...`，不能让最自然的用法全失败。
3. **V4 → qc_asset 适配器**：把已有的 181 个真实 ORCA 资产接进 F，否则 F 只能处理合成数据。
4. **F→T 身份桥**：P/C 落一份 `species_id ↔ substrate_id`、`pathway_id` 映射，`observations.pathway_id` 不能恒为 `None`。
5. **电荷/键级选路**（见 §2.3）：打开 ORCA 打印 + 补解析器 / 走 2mkl→Multiwfn / 删除这两列。
6. **契约补洞**：`from rph_core.v5.contracts import *` 会崩（`__all__` 里的 `SCHEMA_FOLD_ASSIGNMENTS` 未定义，实际常量叫 `SCHEMA_FOLDS`）；`content_hash` 只剥顶层键，嵌套 `review_status` 会改哈希；`obligations.v1` / `run_manifest.v1` 无 validator。
7. **P 的多步衔接校验**：现在能编译出 `A→B`、`C→D` 这种断开的路径且 review 为空。
8. **F 的两个可复现缺陷**（已复现，不是推测）：
   - `sources.step_forming_pairs`（`sources.py:546-548`）把 `a_xyz_idx: None` 当有效值 → M0 graph 里该字段恒为 `None` → 成键对恒空 → **F3 的 3 个 TS 距离特征 12/12 全 `missing`**。
   - `scripts/v5/m0_demo.py:141` 调 API 时没传 `work_dir`，而 `work_dir` 缺省是 `Path.cwd()`（`sources.py:101`）→ manifest 读取 **4/4 `unavailable`**；传对之后 4/4 `valid`。
9. **coverage 的两张清单**：来源覆盖在结构上恒 100%（每行必被登记）；机理完成的 `evidence_available` 硬编码 `False`。

---

## 5　本轮顺带补的 ORCA 实测（与 V5 档案直接相关）

用真实 40 原子底物（`Output/_smoke_s1/S1_ConfSearch/precursor/selected.xyz`）在 ORCA 6.1.1 上实测：

| 项目 | 结果 |
|---|---|
| `! wB97X-D4 def2-SVP ANFreq`，`%pal nprocs 8` | **545.66 s（9 分 6 秒）**，峰值内存 955 MB，正常终止 |
| Hessian 类型 | 解析（`SCF HESSIAN` 块，含 `Van der Waals-Hessian` 即 D4 项） |
| 频率数 | 120 个简正模（3N = 120） |
| 显著虚频（< −50 cm⁻¹） | **8 个**，最低 −270.26 cm⁻¹ |

这条实测有个直接后果：**S1 出来的构象在 ωB97X-D4/def2-SVP 层次上不是极小值**（8 个虚频）。所以 L1 不能只在 L2 几何上做单点，必须先按 L1 自己的方法重新优化——而 `v5.levels.L1` 的 job plan（`geometry_opt` + `frequency`）正是这么设计的，这一点对上了。

---

## 6　建议顺序

1. 先把 6 行未提交改动**提交**（否则 Linux 上测试不绿）。
2. 修 `rph-c run` 默认路径 + 补 `__all__` 的 `SCHEMA_FOLD_ASSIGNMENTS`（两个小 bug，半天）。
3. 接 `qc_jobs`，做一条端到端真算（建议拿 #3 或一个 6 原子小体系），把「资产落盘 → F 读取 → T join」这条链走通一遍。
4. 再做 V4 manifest 适配器与 F→T 身份桥——这两条是"真实数据能不能出数"的分水岭。
5. 电荷/键级的路线最后定，因为它牵动 ORCA 路由和重算成本。

---

## 附　本轮新增/更新的文档

| 文件 | 内容 |
|---|---|
| [`V5_CORE_STATUS.md`](V5_CORE_STATUS.md) | 契约/P/C 逐组件状态（454 行，逐条 file:line） |
| [`V5_FT_STATUS.md`](V5_FT_STATUS.md) | F/T 逐组件状态、真实工作簿复跑结果、V4_ML_CONTRACT 对照 |
| [`ORCA_METHOD_PROBE.md`](ORCA_METHOD_PROBE.md) | ORCA 6.1.1 四档方法 + XTB 频率解析/数值对照 |
| 本文件 | 新状态下的总复核 |
