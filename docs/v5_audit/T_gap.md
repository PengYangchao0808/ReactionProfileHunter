# Agent T · V5 §7「全表标签、产率、选择性与消融」从零到可交付的工程量评估

> 性质：**只读代码审计**。未修改任何源码，未 git 提交，未触碰 `data/v5/` 内容。
> 本文件是本次审计唯一写入物；临时脚本在 `/tmp` 下，审计结束时已删除。
> 基线：仓库 `main` @ `8aca5cc`（V4.0.1）；工作树有 3 处既存改动（`config/defaults.yaml`、`tests/test_fidelity_profile.py`、`tests/test_v4_protocol_contract.py`），与本次审计无关。
> 数据：`data/v5/nitrone_3plus2_dataset_20261130.xlsx`，14,966 字节，SHA-256 `ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf`（实测一致）。
> 审计时间：2026-12-01。

---

## 0. 一句话结论

§2 的**全部统计断言实测成立**（50 行 / 47 编号 / 17 底物串 / 19 组分 / 19 结构对 / 41 数值产率），§8 的**测试断言也成立**（55 通过 4 失败，失败原因正是 `object.__new__` 缺 `rerun_failed_s3` / `rescue_only`），`python -m rph_core --csv … --stop-after s4` **属实**。
但 §7 的 T 线在仓库里**几乎没有可复用代码**：没有 xlsx 导入器、没有 pandas/sklearn/pyarrow、没有标签状态机、没有分组交叉验证、没有基线、没有任何训练代码；`docs/V4_ML_CONTRACT.md` 只定义了**特征列空间**，不覆盖观测台账 / 折分组 / OOF / 选择性单侧约束。
因此 T 从零到可交付约需**新增 2,320–3,860 行**（生产 1,960–3,220 + 测试 360–640），**8 / 13 / 20 人日**（乐观 / 中枢 / 悲观），**不含** P 的化学裁决与 F 的特征管线。
数据侧的坑**不显著拖慢写代码**（约 +1–2 人日防御性解析），但会把 **22/50 行（8/19 结构对）** 挡在本征特征训练之外，并使 §7 的「选择性」与「池×份额分解」两项**在这张表上大概率只能交付「不可估计原因」**。

---

## 1. 数据源实物核对（实测）

### 1.1 复跑 README/§2 的审计程序

命令：用 `/home/xieningke/RPH/.venv/bin/python` + openpyxl 3.1.5，逐字复跑 `data/v5/README.md` 与 V5 计划附录的 `audit_seed.py` 逻辑（展开 Excel 声明的合并区域后统计）。

| 审计项 | 文档声称 | 实测 | 判定 |
|---|---:|---:|---|
| 文件字节 | 14,966 | 14,966 | ✅ |
| SHA-256 | `ec6ae00a…b40eaf` | 同 | ✅ |
| 工作表 | Sheet1 | `['Sheet1']` | ✅ |
| 表头行 / 列数 | 第 2 行 / 11 列 | 第 2 行 / `A2:K52`，11 列 | ✅ |
| 数据区 | 第 3–52 行 | 第 3–52 行，50 条非空行 | ✅ |
| 行数 | 50 | 50 | ✅ |
| 实验编号 | 47 | 47 | ✅ |
| 无编号行 | 1（第 52 行） | 1（第 52 行） | ✅ |
| 底物 SMILES 字符串 | 17 | 17 | ✅ |
| 点号拆分的去重组分 | 19 | 19 | ✅ |
| 原始底物–产物结构对 | 19 | 19 | ✅ |
| 普通数值产率 | 41 | 41 | ✅ |
| 两步总产率 | 1 | 1（`54%（2 steps）`） | ✅ |
| 上界 | 1 | 1（`<10%`） | ✅ |
| `n.r.` | 3 | 3 | ✅ |
| `n.d.` | 1 | 1 | ✅ |
| 空值 | 3 | 3 | ✅ |
| 非空 DOI 去重 | 15 | 15（49 个非空单元） | ✅ |
| dr 行 | #25–28 | 4 行 | ✅ |
| 两端分子式不同的结构对 | 8 | **8（对级）**；按行算 22/50 | ✅（需注口径） |
| RDKit 可读 | 19/19 对 | 50/50 行、19/19 对均可读 | ✅ |

产率单元格分布（实测）：`{numeric: 41, 'n.r.': 3, None: 3, '54%（2 steps）': 1, '<10%': 1, 'n.d.': 1}` —— 与 README §「复现」逐字一致。
dr 单元格（实测）：`[(25,'1:1'), (26,'>20:1'), (27,'>20:1'), (28,'12:88')]` —— 一致。

### 1.2 §2「逐组排工」断言抽查

| 待核断言 | 实测证据 | 判定 |
|---|---|---|
| #2 是两个产物行 | Excel 第 4、5 行均为 `id=2`；底物 SMILES 相同，产物 SMILES **不同**（C20H20N2O4 两种连接） | ✅ |
| #31 是两个产物行 | Excel 第 34、35 行均为 `id=31`；底物相同、产物不同、**两端分子式相同**（C27H37NO2Si） | ✅ |
| #25–28 有 dr | 1:1、>20:1、>20:1、12:88；每行**只有一份产物结构** | ✅ |
| #1 是「54%（2 steps）」 | 单元格 J3 字面 `'54%（2 steps）'`；`%` 是 ASCII U+0025，括号是**全角** U+FF08 / U+FF09 | ✅（解析需注意全角） |
| #46 是氧化条件 | 试剂 `Aliquat 336 0.8eq./Na2WO4·2H2O 0.12eq./H2O2 8eq.`；组成 C24H27NO2 → C24H25NO3（+O，−H2） | ✅ |
| 第 52 行无编号 | A52 / B52 / J52（K52）均为空；**没有任何合并区覆盖第 52 行**（最近的 `A40:A49` 止于 49） | ✅ |

顺带核到的、文档同样写对的化学断言：

- #2「两对原始端点均相差 H₂」：C20H22N2O4 → C20H20N2O4，两行都是（实测）。
- #30「原始两端相差 H₂」：C17H28BrNO3S2 → C17H26BrNO3S2（实测）。
- #36–45「原始两端相差 O₂」：C20H25NO7 → C20H25NO5，10 行同一底物、同一对（实测，底物字符串去重=1）。
- #33/#34「引入氮」：#33 C16H22O5S → C16H23NO5S（+N+H）；#34 C17H16O5 → C18H19NO5（+C+H3+N）（实测）。
- #32「双组分且无产率」：底物含 1 个点号（2 组分），产率 `None`（实测）。
- 逐组排工表覆盖 5+2+6+14+5+1+2+3+10+1+1 = **50 行**，与总行数吻合（实测）。

**没有对不上的断言。** 只有两处口径需要写清楚，否则会误导实现者：

1. **「8 对分子式不同」是对级（19 个去重结构对里 8 个）。** 按行数是 22/50（44%），因为 #4–9 的 1 对重复 6 行、#36–45 的 1 对重复 10 行。做覆盖率分母时必须声明是「行」还是「对」。
2. **`54%（2 steps）` 是全角括号、ASCII 百分号**；而所有 41 个数值产率单元格的 `number_format` 是 `0%`，7 个 General 单元格正好是 4 个字符串标签 + 3 个空值。**两步总产率那个字符串单元格也带 `0%` 格式**（J3），所以「按数字格式判定是否百分比」会误判——必须按文本值解析，格式只作溯源。

### 1.3 我额外量到、文档没写的（对 T 有直接影响）

| 维度 | 实测 | 为什么重要 |
|---|---|---|
| 温度列 | 33 个数值 / 17 个字符串：`reflux`×6、`… (microwave)`×9、`'0-25'`×2 | 条件编码必须同时产出 `temp_c` 与 `is_reflux / is_microwave / temp_min/max` |
| 浓度列 | 41 个字符串、**9 个空值** | `'0.1M'` 需去单位；9 行缺浓度 → 缺失指示变量 |
| 溶剂列 | 14 种，含 4 组混合溶剂（`'AcOH/EtOH (1:1)'`、`'sat. NH4Cl/EtOH (1:1)'`、`'THF/H2O (3:1)'`、`'MeOH/H2O (14:1)'`） | one-hot 会炸成 14 维且混合溶剂语义丢失，需拆分/归并 |
| 试剂列 | 26 种自由文本、15 个空、**1 个纯空格 `' '`**（#12，Excel 第 15 行） | 空格字符串会绕过 `is None` 判空 |
| 时间列 | 22 种字符串：`'16.5 h'`、`'5 d'`、`'30 min'`、`'o.n.'` | 需统一到小时，`o.n.` 是过夜（无确定值） |
| DOI 列 | 3 种前缀并存：`https://doi.org/…`、裸 `10.1021/…`、`doi.org/…`（缺 scheme） | 去重本身仍是 15，但 join/分组必须先归一化 |
| 合并区 | 28 个声明合并区，其中 `B4:B5`、`B34:B35` 承载了 #2/#31 的重复编号 | **不展开合并区会看到 45 个编号而不是 47 个**；这是「50 vs 47」差异的来源 |
| 底物分组 | 按规范 SMILES 去重得 **17 组**，行数分布 `[14,10,6,5,2,2,1×11]` | 外层分组 CV 只有 17 个组、其中 11 个是单行组——宏平均指标会被单行组主导 |
| 数值产率覆盖 | 41 行 / **13 个底物组** / **12 个 DOI** | 与 §2 一致；但 13 组里 **7 组只有 1 条数值观测**（实测逐组计数） |

---

## 2. 现有能力清单（仓库实况）

搜索方式：`grep -rniE` 覆盖 `openpyxl|xlsx|excel|load_workbook|read_excel`、`pandas|pd.read_`、`sklearn|scikit`、`pyarrow|parquet|feather|to_parquet`、`import csv|csv.DictReader` 等模式，排除 `.venv`。

| 能力 | 仓库现状 | 位置 | 可直接复用度 |
|---|---|---|---|
| **xlsx 工作簿导入** | **零**。全仓库无 openpyxl / xlsx / excel 相关代码 | — | 0 |
| CSV 表格读取 | 有 stdlib `csv` 封装，但是**已清洗 CSV** 的按行透传 | `rph_core/steps/mechanism_classifier/clean_adapter.py`、`rph_core/utils/cleaner_adapter.py`、`rph_core/utils/tsv_dataset.py` | 低 |
| 标签口径（数值 / 上界 / n.r. / n.d. / 空 / 两步） | **零**。`_parse_numeric` 只做 `float()`，失败返回 `None`，没有任何状态枚举 | `mechanism_classifier/clean_adapter.py::CleanAdapterV2._parse_numeric` | 0 |
| 产率列 schema | 干净 CSV 里已有 `yield / yield_individual / yield_overall / yield_source / yield_amount / yield_unit / is_censored / is_upper_bound / is_interval` 等 105 列 | `data/reaxys_cleaned.csv`（20 行样例） | 低-中（**只有列名，没有消费者**） |
| dr / 选择性 | **零**。`dr_major`/`dr_minor` 在样例 CSV 里是数值分数，工作簿里是 `'1:1'`/`'>20:1'` 字符串；无 `ln(A/B)`、无单侧约束、无符号翻转 | `clean_adapter.py`、`tsv_dataset.ReactionRecord` | 0 |
| 条件解析（温度/溶剂/浓度/时间/试剂） | **零**。`ReactionRecord` 里全是原样字符串 | `rph_core/utils/tsv_dataset.py:12-40` | 0 |
| 观测台账 / observation_id / group_id | **零**。全仓库 grep 不到 `observation_id`、`yield_scope`、`mechanism_scope` | — | 0 |
| parquet 读写 | **零**。grep 不到 `pyarrow`/`parquet` | — | 0 |
| 分组交叉验证 / 防泄漏 | **零**。`docs/V4_ML_CONTRACT.md` §4.4 只有 `--seed` 随机切分 + `splits.json` + `n_reactions < 20` 守卫（若照抄，13–17 组的数据会直接触发「组数不足」分支） | `docs/V4_ML_CONTRACT.md:205-210` | 概念可借，代码 0 |
| 基线模型 B0–B3 / OOF / 指标 | **零**。全仓库没有任何 `sklearn`/`fit(`/`cross_val` 训练代码 | — | 0 |
| 消融矩阵 | **零** | — | 0 |
| 训练依赖 | `.venv` 装好 numpy 2.4.6、scipy 1.17.1、rdkit 2026.3.6、openpyxl 3.1.5；**没有 pandas / sklearn / pyarrow** | `.venv`、`requirements.txt`（只有 numpy/scipy/rdkit/pyyaml/matplotlib/pytest/rich） | 需环境决策 |
| 备选解释器 | `/home/xieningke/anaconda3/bin/python` 有 pandas 2.3.3、sklearn 1.7.2、pyarrow 21.0.0、rdkit 2026.03.2 | 系统 anaconda | **可用但双解释器** |
| CLI 骨架 | `python -m rph_core` → `v4_orchestrator.main()`；`bin/rph_run` 正常；**`bin/rph` 已坏**（import 已删除的 `rph_core.orchestrator`） | `rph_core/__main__.py`、`bin/` | 低（无 pyproject / setup.py，无 console_scripts） |
| V4→ML 契约 | 有**文档**，无实现；且文档引用的 `tests/test_v4_s3_compat.py`、`tests/test_rph_ml_contract.py` **在本检出中不存在**；D3 提到的 `scripts/audit/train_v15_v4s3.py` **也不存在** | `docs/V4_ML_CONTRACT.md` | 设计可借，代码 0 |

**结论：T 线可以复用的大约只有「CSV 列名词汇表 + 缺失语义枚举 + 版本哈希思路」，实测量级约 150–250 行的设计工作量，不是可执行代码。**

### 2.1 `s0_record.py` 的 trusted CSV 与 V5 工作簿的差距

`load_s0_reaction_record` 读的是**另一类东西**：它不是标签容器，是**机理输入容器**。

| 维度 | `s0_record.py` 要求 | V5 工作簿提供 | 差距性质 |
|---|---|---|---|
| 物理格式 | UTF-8 CSV，`csv.DictReader`，一行一个 `rx_id` | xlsx（zip+xml），50 行 / 47 编号 / 2 个双产物实验 | 需**全新 reader**，不是格式转换 |
| 必填字段 | `rx_id`、`product_smiles_main`、`rxn_smiles_mapped`、`reaction_type`、`mapping_trusted_for_mechanistic`、`mechanistic_forming_bonds`（**恰好 2 对**） | 只有「底物SMILES / 产物SMILES」，**既无映射、也无成键、也无反应类型、也无 trusted 位** | 缺的是**化学判定**，P 必须补 |
| 结构与主键 | 单产物、单前体 | 双产物（#2/#31）、双组分（#24–28、#32）、无编号行 | 需 experiment→observation 展开 + 稳定 ID 合成 |
| 失败模式 | 缺字段 / 不可信 / 成键数≠2 → 直接 `raise` | 大量自由文本、空值、纯空格、全角字符 | T 需要「软失败 + 状态机」，不能照抄 raise 风格 |
| 条件与标签 | **完全不读**，只把整行塞进 `raw_row` 并算 `source_row_hash` | 温度/溶剂/浓度/试剂/时间/产率/dr 是 T 的全部原料 | **T 侧全新**，没有一行可复用 |

另有一个 T 需要知道的耦合点：`s0_record.py:93` 硬性要求 `len(mapped_forming_bonds) == 2`。经典协同 [3+2] 恰好是 2 条新 σ 键，所以对「守恒的单步 [3+2]」没问题；但 §2 里 **22/50 行**（8/19 对）的原始端点不守恒（脱保护 / 氧化 / 还原 / 引入氮），P 若要为它们登记多步路径，这条「恰好 2 对」的断言就会成为 P 侧的硬约束。**T 的 `reaction_id` 绑定依赖 P 能否为这些行产出合法机制记录。**

### 2.2 `docs/V4_ML_CONTRACT.md` 能否直接服务 §7 的三张 parquet 表与 B0–B3

**能直接继承的（约 5 处）：**

1. **缺失语义**：§3 的「每列恒在，缺失 = NaN + `<column>_missing_reason` 枚举」+ 四枚举（`MISSING_ARTIFACT` / `MISSING_MANIFEST_ENTRY` / `DEGRADED_FALLBACK` / `NA_STRUCTURE`）→ 可平移到 `observations.parquet`，但**必须补第五类**（`LABEL_NOT_REPORTED`），因为 `n.r.` / `n.d.` 不是 artifact 缺失，而是实验没有报告。
2. **版本机制**：§4 的 `SCHEMA_VERSION` 单一常量 + `schema_signature` 内容哈希 + 训练前硬断言 → 三张表都可直接套，省设计时间。
3. **META 列对齐**：§1.2 的 `reaction_id / branch_id / condition_id / temperature_c / yield_fraction / dr_major / dr_minor` 与 §7 的 `observation_id / experiment_id / source_row_id / product_id / pool_id / condition_id / group_id` 有 3 个字段（`condition_id`、`temperature_c`、`yield_fraction`↔`value`）可直接对齐，`source_row_hash`↔`source_row_id` 的溯源思路也一致。
4. **双温轨道**：§4.5 明确 `temperature_c` 是实验量、`thermochemistry.temperature_K` 是计算量 → 正好对应 V5 的边界「实验温度热修正归 T，计算温度归 C」。这条边界值得照抄。
5. **`nan_policy` 可执行化**（`keep`/`drop`/`zero_fill`）+ §3.4「隐式零填充禁止」→ T 的预处理可以直接采用，避免训练折信息泄漏到填充统计量。

**不能直接服务的（§7 的实质逻辑，全部要新写）：**

| §7 要求 | 契约里有什么 | 判定 |
|---|---|---|
| 标签区间/单侧（`<10%`、`>20:1`、`n.r.`、`n.d.`、两步） | 只有单值 `yield_fraction`；§3 的缺失语义是**内插缺失**，不是**删失/单侧** | ❌ 新写 `value_kind + lower + upper` 状态机 |
| 选择性 `ln(A/B)` + 单侧约束 + A/B 翻转 | 只有 `dr_major`、`dr_minor` 两个分数列，是「一对已经配好对的数」，没有 A/B 身份、没有不等号、没有变换 | ❌ 新写 |
| `Y_i = Y_pool × S_i` | 无 pool/份额概念 | ❌ 新写 |
| **折分组 / 防泄漏** | §4.4 只有 `--seed` **随机**切分（按 reaction）+ `n_reactions < 20` 守卫 | ❌ **完全新写**：按活性底物身份冻结外层折、同实验同折、内层按组切分、留文献/骨架敏感性 |
| 逐观测 OOF (`oof_predictions`) | 无此表 | ❌ 新写 |
| B0–B3 基线 + MAE(百分点) + 底物宏平均 | 无任何模型/指标定义 | ❌ 新写 |
| 精度消融矩阵 | 无 | ❌ 新写 |
| 条件特征编码 | `temperature_c` 在契约里被列为 **TARGET**（§1.2 deployable matrix 的 TARGET(4) 含 `temperature_c`），而 §7 要把它当**条件协变量**喂给 B1/B3 | ⚠️ **语义冲突**，必须显式重定义，不能"直接服务" |

**关键判断：契约定义的是「特征侧列空间」，§7 需要的是「标签侧观测台账 + 评估协议」。两者只在命名与缺失枚举上重叠。**
可以合理估计：契约的复用能省 **约 150–250 行设计/胶水**（约占 T 总新写量的 6–10%），**不会**显著降低 T 的新写量。理由有三：

- 契约没有一行可执行代码（`RPH_Postprocess` / `rph_features` / `rph_ml` / `rph_schemas` 在本机**不存在**，`/home/xieningke/RPH_Postprocess` 不存在）；
- 契约的标签表示是**标量**，§7 是**区间/单侧 + 口径标签**，数据结构不兼容；
- 契约的切分是**随机**，§7 是**分组冻结**，算法不兼容。

---

## 3. 必须新写的模块清单（职责 + 粗略 LOC）

命名沿用 §8 的 `rph-t` 前缀，建议包名 `rph_t/`，与既有 `bin/rph_run` 同风格加一个 `bin/rph-t` 包装（本仓库没有 pyproject/setup.py，没有 console_scripts 机制）。

| # | 模块（建议路径） | 职责 | LOC（乐观/悲观） |
|---|---|---|---:|
| 1 | `rph_t/importers/workbook.py` | openpyxl 只读加载；断言表头/Sheet1/11 列；**展开 28 个声明合并区**（不 forward-fill）；保留原始单元格值、`data_type`、`number_format`、行号、来源哈希；不改源文件 | 220 / 340 |
| 2 | `rph_t/labels/yield_label.py` | 产率分类：`numeric`(×100)、`upper_bound`、`no_reaction`、`not_determined`、`missing`、`two_step_total`；`yield_scope` 枚举；`lower/upper/point` 三元表示 | 90 / 150 |
| 3 | `rph_t/labels/selectivity.py` | dr 解析（`a:b`、`>a:b`、`<a:b`）→ `ln(A/B)`；A/B 身份绑定；顺序反转时同步翻转不等号；单侧约束类型 | 80 / 140 |
| 4 | `rph_t/labels/decompose.py` | 同实验/同分母/产物覆盖检查 → `Y_i = Y_pool × S_i`；「所报告产物合计」单列；不可分解时写原因 | 70 / 120 |
| 5 | `rph_t/conditions/parse.py` | 温度（数值 / reflux / microwave / range）→ `temp_c, is_reflux, is_microwave, temp_min, temp_max`；浓度 `'0.1M'`→float；时间 `h/d/min/o.n.`→小时；溶剂归一 + 混合溶剂拆分；试剂自由文本按 `/` 拆组分 + 当量解析 + 类别标记（碱/酸/金属/氧化剂/还原剂/催化剂/分子筛） | 240 / 390 |
| 6 | `rph_t/conditions/encode.py` | sklearn `ColumnTransformer`：数值（中位数填充+标准化）、类别（训练折内 one-hot）、缺失指示；**全部只 fit 训练折** | 70 / 130 |
| 7 | `rph_t/ledger/observations.py` | 观测台账组装：`observation_id / experiment_id / source_row_id / product_id / pool_id / condition_id / group_id / value_kind / lower / upper / units / yield_scope / provenance`；ID 生成规则 + 去重 + 版本化；写 `observations.parquet` + sidecar meta | 170 / 270 |
| 8 | `rph_t/ledger/coverage.py` | 来源覆盖 / 机理完成 / 标签覆盖三本账；按行、按对、按底物组、按 DOI 报分母；`rph-t coverage` 的输出 | 90 / 160 |
| 9 | `rph_t/splits/group_folds.py` | 外层按活性底物身份（缺 P 时退化为规范底物 SMILES）冻结；同实验全产物同折；确定性 seed + 冻结折文件；内层按组再切；留文献/骨架敏感性对照 | 170 / 260 |
| 10 | `rph_t/models/baselines.py` | B0 折内均值；B1 条件 Ridge；B2 本征 Ridge；B3 本征 Ridge + 条件残差 Ridge | 200 / 320 |
| 11 | `rph_t/eval/oof.py` + `metrics.py` | 外层循环 + 内层 `cross_val_predict` 等价实现 + OOF 拼接 + 写 `oof_predictions.parquet`；MAE(百分点)、底物宏平均 MAE、逐组残差；**删失标签单独评「是否落在界内」** | 200 / 320 |
| 12 | `rph_t/ablations.py` | F1 / F1+F2 / +F3 / +F4 四档；L4/L3/L2/L1 协议差；所有对照在**交集观测 + 同一折**上；同时报原始覆盖、配对数、计算成本 | 130 / 230 |
| 13 | `rph_t/contracts.py` | 三张表的 dataclass/schema + 版本常量 + 签名哈希 + 读取端断言 | 110 / 190 |
| 14 | `rph_t/cli.py` + `bin/rph-t` | 子命令 `import-workbook / fit / evaluate / coverage`；显式传入上游版本化文件 | 120 / 200 |
| 15 | `tests/test_t_*.py` | 夹具工作簿、标签状态机、dr 符号翻转、折泄漏（同实验必须同折）、基线冒烟 | 320 / 560 |
| 16 | `tests/fixtures/` 构造器 | 从真表裁一个 6–8 行的小 xlsx 夹具，覆盖全部标签类型 | 40 / 80 |
| | **合计** | | **2,320 / 3,860** |

### 3.1 §7 技术要求逐项落地成本

| §7 技术要求（逐条） | 落地模块 | 关键难点 | LOC | 人日 |
|---|---|---|---:|---:|
| **标签口径**：普通百分比 / 上界 / `n.r.` / `n.d.` / 空值 / 两步总产率 | 2 | 6 类值互斥判定；全角括号；`number_format` 不可作为判据（两步总产率单元格也是 `0%` 格式） | 90–150 | 0.5–1.5 |
| **`Y_i = Y_pool × S_i`** | 4 | 同实验同分母校验、产物覆盖率、不可分解时写原因 | 70–120 | 0.5–1.0 |
| **选择性 `ln(A/B)` 与单侧约束符号翻转** | 3 | A/B 身份必须先由 P 给出；`>20:1` 是单侧界；原文顺序反转要同步翻转不等号；`1:1`→0 是退化点 | 80–140 | 0.5–1.5（**数字另需 P**） |
| **B0–B3 四个基线** | 10 | 预处理只 fit 训练折；固定正则强度不选参；B3 的残差两阶段 | 200–320 | 2–4 |
| **分组交叉验证与防泄漏**：外层按活性底物冻结、同实验同折 | 9 | 缺 P 时以规范底物 SMILES 退化；47 个实验里 2 个双产物必须同折；17 个组里 11 个单行组 | 170–260 | 1–2 |
| **精度消融矩阵**（F1 / +F2 / +F3 / +F4，L4–L1 协议差） | 12 | 所有对照必须同折 + 交集观测；同时报覆盖、配对数、成本 | 130–230 | 1–2 |
| （支撑）观测台账 / 三张 parquet | 7、13 | schema、ID 生成、版本签名、溯源列 | 280–460 | 1.5–3 |
| （支撑）条件特征编码 | 5、6 | 26 种自由文本试剂、14 种溶剂、混合类型温度 | 310–520 | 2–4 |
| **合计（§7 技术项 + 直接支撑）** | | | **1,330–2,200** | **9–19** |

拆分口径：

- **T 无 F 依赖的子集**（模块 1–9、13–16 + B0/B1 与 OOF 框架）：**约 1,980–3,310 行**。
- **依赖 F 的 parquet**（B2、B3、12 全量消融）：**约 300–520 行**。
- **依赖 P 的裁决才有数字**（模块 3、4 的产出、模块 8 的机理完成账）：**代码约 150–300 行，但数值不可估计**。

---

## 4. 训练实验矩阵的成本（B0–B3 各多少行）

| 组件 | 内容 | LOC（乐观/悲观） |
|---|---|---:|
| **B0 折内均值** | `DummyRegressor(strategy='mean')` 语义；需处理空折与受限标签；输出常数预测 | 25 / 40 |
| **B1 条件 Ridge** | 温度/范围/回流/微波/时间/溶剂/浓度/活化方式/试剂 → 预处理管线 + Ridge（固定正则强度，不选参） | 90 / 140 |
| **B2 本征 Ridge** | 与 F 的 `path_features.parquet` 按 `observation_id` 交集对齐；缺失处理在训练折拟合；特征族掩码 | 70 / 110 |
| **B3 本征+条件残差** | 内层 OOF 本征预测 → 条件 Ridge 拟合残差 → 外层 `f_fold` 重拟合；严格按 §7 伪代码 | 100 / 150 |
| **折外循环 + 指标** | 外层组切分、内层组切分、OOF 拼接、MAE(pp)、底物宏平均、逐组残差、删失符合率 | 220 / 330 |
| **消融矩阵** | 四档特征 + 四档协议；同折同交集约束；覆盖/配对数/成本列 | 150 / 260 |
| **合计** | | **655 / 1,030** |

观测规模（决定这张矩阵到底能估出什么）：

- 可训练观测：**41**（若把两步总产率当独立口径则 42 个标签单元）。
- 底物组：**13**（其中 **7 组只有 1 条数值观测**，6 组有多条）。
- 外层 5 折组 CV：每折留出约 3–4 个组，训练组约 10–13 个；最大组 14 行（占 28%）。
- 结论：**B1 在这张表上可估**；**B2/B3 取决于 F 的产出**；**「底物宏平均 MAE」会被 7 个单观测组主导**，必须同时报「按观测加权 MAE」，否则两个数会互相打架。§7 已经写了「同一底物 14 行的条件系列另报组内误差」——建议再加「单行组的宏平均贡献占比」这一列。

---

## 5. §8 回归基线复跑（实测）

命令（在仓库根目录用 `.venv/bin/python` 执行，不触发真实 QC）：

```bash
.venv/bin/python -m pytest -q tests/test_s0_record_restore.py tests/test_v4_atom_mapping_contract.py \
  tests/test_atom_mapping_peb.py tests/test_v4_variant_orchestration.py tests/test_orca_irc.py
```

实测输出尾部：

```text
FAILED tests/test_s0_record_restore.py::test_record_driven_s0_is_written_before_s1_and_preserved_at_s1_stop
FAILED tests/test_v4_variant_orchestration.py::test_variant_registry_drives_all_variants_into_s3_with_prefixed_ids
FAILED tests/test_v4_variant_orchestration.py::test_shared_ts_seed_is_promoted_to_s3_intermediate
FAILED tests/test_v4_variant_orchestration.py::test_variant_failure_does_not_abort_other_variants
4 failed, 55 passed, 1 warning in 1.36s
```

**与 §8 的「55 项通过、4 项失败」完全一致。** 失败原因也一致：

- `AttributeError: 'V4Orchestrator' object has no attribute 'rerun_failed_s3'`（`rph_core/v4_orchestrator.py:172`）
- `AttributeError: 'V4Orchestrator' object has no attribute 'rescue_only'`（`rph_core/v4_orchestrator.py:1110`）

根因确认：`V4Orchestrator.__init__`（`v4_orchestrator.py:61-91`）会设 `self.rerun_failed_s3` / `self.rescue_only`，而测试用 `object.__new__` 绕过了 `__init__`（`tests/test_s0_record_restore.py:86`、`tests/test_v4_variant_orchestration.py:35`）。**这是测试夹具缺陷，不是生产缺陷**；正常入口不会出现。文档「由 C 补齐测试构造方式」的判断成立，修复量约 4 行（每个失败测试补三个属性），成本 < 0.5 人日。
测试耗时 1.36 s、`test_orca_irc.py` 全部 monkeypatch 掉 `_run_orca`，**没有触发真实 ORCA/CREST**，符合任务要求。

---

## 6. CLI 契约核实

| §8 预定 | 现状 | 判定 |
|---|---|---|
| `rph-t import-workbook` | 不存在；无 `rph_t` 包、无 `bin/rph-t`、无 pyproject/console_scripts | ❌ 待建 |
| `rph-p compile` | 不存在 | ❌ 待建 |
| `rph-c plan/run/resume` | 不存在 | ❌ 待建 |
| `rph-f extract` | 不存在 | ❌ 待建 |
| `rph-t fit/evaluate` | 不存在 | ❌ 待建 |
| `rph-t coverage` | 不存在 | ❌ 待建 |
| `python -m rph_core --csv trusted.csv --rx-id ID --output DIR --stop-after s4` | **属实**。`rph_core/__main__.py` → `v4_orchestrator.main()`；`--csv`/`--rx-id`/`--output` 必填，`--stop-after` 默认 `s4` | ✅ |

两点附注：

1. `--stop-after` 的实际 choices 是 `{s1,s2,s3,s4}`，**不含 `s0`**；`rph_core/AGENTS.md` 里写的 `{s0,s1,s2,s3,s4}` 已过时。V5 文档用的是 `s4`，所以引用本身没错，但若有人想「只跑到 S0」会直接 argparse 报错。
2. `bin/rph` 是坏的（`from rph_core.orchestrator import main`，该模块已按 V4 清理删除）；当前可用入口是 `bin/rph_run` 与 `python -m rph_core`。新建 `bin/rph-t` 时不要照抄 `bin/rph`。

---

## 7. 结论：新增代码量、人力、置信度

### 7.1 新增代码量

| 口径 | LOC |
|---|---:|
| 生产代码（模块 1–14） | **1,960–3,220** |
| 测试（15–16） | **360–640** |
| **合计** | **2,320–3,860**（排程按 **2,300–3,900** 取整） |

其中 **T 无 F 依赖的子集约 1,980–3,310 行**；依赖 F 的约 300–520 行；依赖 P 裁决才有数字的约 150–300 行（但产出会是「不可估计原因」）。
作为量级参照：`rph_core` 现有 132 个 `.py`、54,088 行（约 410 行/文件），T 包 14 个模块落在 2–4k 行是同一量级。

### 7.2 人力估算（1 名熟悉 Python/数据/化学数据的工程师）

| 阶段 | 乐观 | 悲观 |
|---|---:|---:|
| 环境与依赖（pandas/sklearn/pyarrow 进 `.venv` 或定 anaconda 双解释器） | 0.5 | 1.5 |
| 导入器 + 标签状态机 + 条件解析（含真数据长尾迭代） | 3.0 | 7.0 |
| 台账 + 覆盖账 + 折分组 | 2.0 | 4.0 |
| B0–B3 + OOF + 指标 | 2.0 | 4.0 |
| 消融 + CLI + 契约 + 测试 | 1.5 | 3.5 |
| **合计** | **8 人日** | **20 人日** |

中枢 **≈13 人日**。
**不含**：P 的化学裁决（见 §8）、F 的特征管线（若 F 缺位而由 T 兼做，再加 6–10 人日）、真实 QC 结果回填。

### 7.3 置信度

| 断言 | 置信度 | 依据 |
|---|---|---|
| §2 数据统计 | **高** | 逐格实测，与文档逐字一致 |
| §8 测试 55/4 | **高** | 实跑复现，失败原因逐条对上 |
| CLI `python -m rph_core … --stop-after s4` | **高** | `--help` 与源码双确认 |
| 现有可复用能力「近零」 | **高** | 全仓库 grep 无 xlsx/pandas/sklearn/pyarrow/训练代码 |
| LOC 区间 2,320–3,860 | **中高**（±30%） | 模块职责已逐条落到真实数据长尾；最大不确定是条件/试剂自由文本解析器 |
| 人日 8–20（中枢 13） | **中**（±40%） | 强依赖开发者对 sklearn 与化学数据格式的熟悉度；长尾字符串数量不可精确预估 |
| 数据问题拖慢量 | **中** | 代码侧可估（+1–2 人日），但等待 P 裁决的串行时间不可估 |

**未核实项**（按任务要求如实标注）：

- `RPH_Postprocess` / `rph_features` / `rph_ml` / `rph_schemas` 在本机**不存在**，其真实成熟度与接口**未核实**；F 线是否已有人开工**未知**。
- `.venv` 缺 pandas/sklearn/pyarrow，但 `pip` 可连 PyPI（实测下载 `scikit-learn 1.9.1` wheel 成功）、anaconda3 base 已装齐 —— **采用哪套解释器未决**，本报告只报事实。
- dr 的 `12:88` 是 major:minor 还是 minor:major、`>20:1` 是哪一侧为上界、#25–28 的两份立体产物分别在 A 还是 B —— **表里没有列名/注释，未核实**。
- #2 的 41%/28%、#31 的 39%/51% 是否同一分母、是否经分离纯化 —— 表里没有注明，**未核实**。
- `54%（2 steps）` 的「两步」具体是哪两步 —— **未核实**。
- 真实 QC 算力、#3 端到端试算、全表耗时 —— 本次按任务要求**未执行**真实 ORCA/CREST 作业。

---

## 8. 数据侧的坑（单独一节）

### 8.1 四个已知点的实测裁定

| 坑 | 实测 | 对 T 的**代码**影响 | 对 T 的**数字**影响 |
|---|---|---|---|
| **dr A/B 顺序** | #25–28 只有 4 行，每行**只有一份产物结构**；dr 是 `1:1` / `>20:1` / `>20:1` / `12:88`（2 个单侧界、1 个点、1 个 0 点 `1:1`） | 小：`ln(A/B)` + 不等号翻转约 40 行 | **大**：点标签只有 1 个（`12:88`→−1.992），`1:1`→0 是退化的；`>20:1` 只能当单侧约束。**§7「选择性」这张表在当前数据上不可监督学习**，只能交付「同体系逐条件排序 + 界限符合率」。且必须先等 P 给出两个立体产物的身份，否则 `ln(A/B)` 连符号都定不下来 |
| **#2 / #31 双产物** | #2：第 4、5 行，产物不同、两端**均差 H₂**（氧化）；#31：第 34、35 行，产物不同、两端**分子式相同**（区域/立体异构） | 小：`product_id` 赋值 + 双产物绑定约 60 行 | **中**：#2 的 41%/28% 是「先 [3+2] 再氧化」的哪一级产率？T 只能标 `yield_scope=unresolved` 并把它排除在口径敏感的训练子集之外。#31 是干净的双产物（同式异构），可用于「同一实验两条产物同折 + 产物比例」的**唯一可用样本** |
| **#33 / #34 组成变化** | #33 C16H22O5S→C16H23NO5S（+N+H）；#34 C17H16O5→C18H19NO5（+C+H3+N） | 小：`yield_scope` 与 pathway 未绑定时的状态位约 30 行 | **中**：#33 的 79% 是否一锅总产率未定；#34 本就无产率。两条都要求 P 先定义原位活性硝酮，否则 T 的 `reaction_id` 为空、无法进本征特征训练 |
| **第 52 行无来源** | ID、DOI、产率全空；底物/产物/浓度(0.064M)/温度(80℃)/时间(5h) 均与 #47 不同；**无合并区覆盖该行** | **极小**：合成 `source_row_id` + `provenance=missing` 约 10–15 行 | **极小**：1 行、不可追溯，只能进「结构可算、标签待补」桶；永远不能用于跨文献敏感性分析 |

### 8.2 四个坑之外，真正压住进度的是「不守恒行」

实测：**8/19 结构对、22/50 行（44%）** 的原始底物→产物分子式不同（#2×2、#4–9×6、#30、#33、#34、#36–45×10、#46）。按 §2 自己的说法，这些都必须先由 P 判定「脱保护 / 氧化 / 还原 / 引入氮」的上游步骤，才能登记成守恒的 [3+2] 边。这意味着：

- **T 的覆盖账无法结账**，直到 P 给出每条路径的 `pathway_id`；
- **F 的路径特征（F3/F4）无法生成**，于是 T 的 B2/B3 与消融在这 22 行上是空值；
- 41 个数值标签里，**18 个**（#2×2、#4–9 中的 5 个、#30、#33、#36–45 中的 8 个、#46）正好落在这些不守恒行上（实测逐行计数；另有 1 个上界 `<10%` 与 2 个非数值标签也落在其中）；剩余 23 个里，#31 的 2 行分母口径待核，**只有约 21–23 个观测**可以立刻用于「本征特征」训练。

### 8.3 进度拖慢的定量判断

| 影响面 | 估计 |
|---|---|
| T 的**防御性解析**（全角字符、纯空格、混合类型、空值、DOI 前缀） | **+150–300 行、+1–2 人日** |
| T 的**状态机**（`value_kind`、`yield_scope`、`provenance=missing`、`not_estimable(reason)`） | 已计入 §3 模块 2/4/7/8，不额外加 |
| **等待 P 裁决的串行阻塞** | 硬化学裁定：**7 组 22 行**（#2、#4–9、#30、#33、#34、#36–45、#46，非守恒）；结构/活性物种裁定：**4 组 22 行**（#10–23 同活性图、#24–28 双反应物+A/B、#31 双产物、#32 双组分）；**合计 11 组 44 行（88%）**。这些行不都阻塞标签本身，但**都阻塞 `pathway_id` 绑定**，因而阻塞本征特征与覆盖账。→ **+4–8 人日**的化学裁决时间，**串行压到 T 的最终数字上**；T 的代码可以先跑 B0/B1 |
| **两项任务的可交付性缩水** | 「选择性」与「池×份额分解」在这张表上**大概率只能交付「不可估计原因」**；建议在 M0 就把这两项标成 `not_estimable` 分支，别等 M3 才发现 |
| **风险** | 若 P 判定 #2/#4–9/#30/#36–45/#46 中的多数需要额外基元步骤，T 的可用观测会从 41 掉到 **约 21–23**（去掉 18 个非守恒数值标签，再扣 #31 的 2 行口径待核），B1 仍可跑但宏平均将极度不稳定 |

一句话：**这些数据问题几乎不拖慢「写代码」，但会显著拖慢「出数字」，并让 §7 的三个任务里有两个（选择性、池分解）在这张表上变成「写得出、估不出」。**

---

## 9. 交付建议（供排程参考）

| 里程碑 | 内容 | 依赖 | 人日 |
|---|---|---|---:|
| **T1（可立即开工）** | 导入器 + 标签状态机 + 条件解析 + 覆盖账 + 折分组 + B0/B1 + OOF/指标 | 无（只用 `.venv` + openpyxl，或先装 pandas/sklearn） | 5–9 |
| **T2（待 F）** | B2/B3 本征基线 + 本征/条件联合 OOF | F 的 `path_features.parquet` | 2–4 |
| **T3（待 P）** | 选择性 `ln(A/B)` + 池分解 + 精度消融矩阵 | P 的 `reaction_graph.v1.json`（含 A/B 身份与 pathway） | 1–3（代码）+ 串行等待 |
| **T0（零成本）** | 把 §7 的「选择性」「池分解」预设为 `not_estimable` 分支，M0 就冻结口径 | 无 | 0.5 |

> 里程碑合计不含 §7.2 的「环境与依赖」0.5–1.5 人日；四个里程碑相加 8.5–16.5 人日，与总计 8–20 人日一致。

---

## 10. 复现命令

```bash
# 0) 目录与哈希
sha256sum data/v5/nitrone_3plus2_dataset_20261130.xlsx
stat -c '%s' data/v5/nitrone_3plus2_dataset_20261130.xlsx

# 1) 数据审计（§1.1）
.venv/bin/python - <<'PY'
import hashlib
from collections import Counter
from pathlib import Path
from openpyxl import load_workbook

src = Path("data/v5/nitrone_3plus2_dataset_20261130.xlsx")
book = load_workbook(src, data_only=True)
sheet = book["Sheet1"]
for region in list(sheet.merged_cells.ranges):
    value = sheet.cell(region.min_row, region.min_col).value
    sheet.unmerge_cells(str(region))
    for row in sheet.iter_rows(min_row=region.min_row, max_row=region.max_row,
                               min_col=region.min_col, max_col=region.max_col):
        for cell in row:
            cell.value = value
rows = [r for r in sheet.iter_rows(min_row=3, values_only=True) if any(v is not None for v in r)]
print("sha256", hashlib.sha256(src.read_bytes()).hexdigest())
print("rows/numbered/substr/pairs", len(rows),
      len({r[1] for r in rows if r[1] is not None}),
      len({r[2] for r in rows if r[2]}),
      len({(r[2], r[3]) for r in rows if r[2] and r[3]}))
print("fragments", len({f for s in {r[2] for r in rows if r[2]} for f in s.split(".")}))
print("yield", dict(Counter("numeric" if isinstance(r[9], (int, float)) else str(r[9]) for r in rows)))
print("dr", [(r[1], r[10]) for r in rows if r[10] is not None])
book.close()
PY

# 2) 五个测试文件（§5）
.venv/bin/python -m pytest -q tests/test_s0_record_restore.py tests/test_v4_atom_mapping_contract.py \
  tests/test_atom_mapping_peb.py tests/test_v4_variant_orchestration.py tests/test_orca_irc.py

# 3) CLI 形态（§6）
.venv/bin/python -m rph_core --help
```

---

*报告完。本报告只读审计，未修改任何源码，未 git 提交，未改动 `data/v5/`。*
