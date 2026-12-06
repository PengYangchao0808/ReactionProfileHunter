# Agent P · V5 §4 差距审计（只读）

**审计对象**　`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md` §4「Agent P · 化学定义与 S0」
**代码基线**　`8aca5cc`（V4.0.1 `3abbaec` + V5 计划文档提交）；工作区已有他人未提交改动，本审计只读、未改动任何源码
**审计方式**　逐行读源码 + `grep` 交叉验证 + 只读解析 `data/v5/nitrone_3plus2_dataset_20261130.xlsx`（openpyxl 3.1.5）
**结论口径**　每行都给 `文件:行号`。标「未核实」者表示没有读到位，不作推断。

---

## 0　一句话结论

§4 要求的是一条**新的编译管线**（原始前体 → 活性物种 → 基元步骤 → 产物），而现有 S0 是**一条单边生成器**（1 个前体串 → 1 个产物串，恰好 2 条成键，映射由外部 CSV 预先给定）。差距的主体不在「改多少函数」，而在于 **V5 的源数据里根本没有原子映射**（工作簿 11 列，无映射列），而仓库内也**没有任何映射器**。这条断链决定了工作量区间和置信度。估算：**新增 1.4k–2.1k LOC、修改 0.64k–1.07k LOC、18–22 处修改点、15–30 人日**（乐观/悲观）。

---

## 1　逐项核实结论

### 1.1　`s0_record.py::load_s0_reaction_record`

| 项 | 实测 |
|---|---|
| 签名 | `load_s0_reaction_record(csv_path: Path, rx_id: str) -> S0ReactionRecord`（`s0_record.py:66`），只读单条记录 |
| 硬性要求 ① | `rxn_smiles_mapped` 必须存在且含 `>>`；缺失即 `ValueError`（`:82-83`、`:155-162`） |
| 硬性要求 ② | `mapping_trusted_for_mechanistic` 必须为真，否则 raise（`:85-90`） |
| 硬性要求 ③ | `mechanistic_forming_bonds` **恰好两对**，否则 raise（`:92-97`）；且两对都必须存在于产物分子中（`:254-271`） |
| 整行 | 携带。`raw_row=dict(row)`（`:127`），`source_row_hash = sha256(json.dumps(row))` 是**整行**哈希（`:108-110`） |
| 索引换算 | 产物侧：map# → mapped-product idx → 报为 `geometry_product_smiles_idx`（`:185-207`，注释 `:225-228` 记录了一次 V4 回归） |

**能否直接服务 V5 多角色图：不能。** 缺四样东西，且都是结构性的：

1. **单一产物**。`product_smiles_main` + 一条 `>>`，无法承载 #31 的两个产物分支。
2. **单一前体串**。`canonical_precursor_smiles` 一个字段；#24–28 的两个反应物是点号拼在一个格子里的字符串，进 S0 后仍是「一个前体」，不是 `species[]`。
3. **没有中间体/活性物种**。图上只有 `N_reactants` 与 `N_product`；`#33/#34` 的「原位硝酮」在数据模型里无处安放，而这两行的分子式实测差 `+N+H`（#33）、`+C+N+3H`（#34），当前 loader **不检测守恒**，会静默产出一条不守恒的「主边」。
4. **成键数固定为 2、且只表达「成」不表达「断」与「级**。`_validate_mapped_reaction_bonds` 只校验产物侧存在，precursor 侧的唯一性检查结果被丢弃（`:265` 调 `_map_number_to_atom(precursor)` 后未使用返回值）。

可复用碎件：`_split_mapped_reaction`（`:155-162`）、`_bond_pairs`（`:165-182`）、`_build_map_to_product_smiles`（`:210-239`，已被 `s0_artifact_writer.py:25-27` 复用）、`_map_number_to_atom`（`:242-251`）。

### 1.2　`s0_artifact_writer.py`：`write_s0_artifacts` / `_build_mechanism_graph` / `_source_data`

- **落盘清单**（`:103-167`）：`mechanism.json`、`reaction_context.json`、`mechanism_graph.json`、`variant_registry.json`、`dr_branch_plan.json`、`atom_map_smiles.json`、`atom_mappings/<variant>.json`。文档说「已写 registry、branch plan 和 mapping」——**属实**。
- **`_build_mechanism_graph`（`:172-216`）只构造主边**——**属实**。节点固定 2 个（`N_reactants` / `N_product`），边固定 1 条 `N_reactants→N_product`，路径固定 `"primary"`（`:186-213`）。`forming_bonds` 存的是 **map#**（`:204`），不是产物下标——值域与文件名不一致，靠 `forming_bonds_annotated` 双侧记录才补齐（`:173-179`）。
- **`_source_data`（`:252-259`）带入整行**——**属实**，且威力比文档说的大：`mechanism_graph.json` 里因此**内嵌了 yield / dr / 温度 / 溶剂等全部 105 列**。改一个产率数字，`mechanism_graph.json` 的字节内容就变，`source_row_hash` 也变（`:108-110`），而 `source_row_hash` 进了 `S0ReactionRecord.signature_payload()`（`:45-63`）→ 直接改变 checkpoint 签名。这与 §4 验收「改变条件/标签后，P 输出的化学内容哈希不变」**正面冲突**。
- `_atom_map_smiles_payload`（`:280-333`）是现有映射契约的实体，含 map# ↔ product-SMILES idx 双向表 + `mapping_digest`（`:297-305`），可作 V5 映射块的骨架。

### 1.3　`dr_completion.py::_select_flip_targets`

- 逻辑（`:315-336`）：取候选手性中心 map# 全集 → 若 `component_atoms` 里有 `"furan"`，**只返回呋喃侧的**（`:330-334`），否则返回全集（`:336`）。呋喃先验确实在这里，硬编码字符串 `"furan"` 另见于 `_extract_component_atoms`（`:210-211`，读 `resolver_provenance` 的 `furan_atoms`）。
- **耦合面比「一个先验」大得多**，它是一条主链路：

```
_select_flip_targets (dr_completion.py:315)
  ← _build_branches (:253-256)
  ← build_dr_branch_plan (:56-62)
  ← write_s0_artifacts (s0_artifact_writer.py:49-53，无条件调用，异常才降级)
  → DRBranchPlan.branches
  → _product_variant_from_branch (s0_artifact_writer.py:219-231)
  → variant_registry.json
  → V4Orchestrator._load_variants (v4_orchestrator.py:1574-1599)
  → S1 变体循环 (v4_orchestrator.py:436-586) / S2 变体循环 (629+)
```

即：**DR 翻面结果今天直接决定 S1/S2 真实计算的产物个数**。V5 要求「Dr 数值、major/minor 或自动翻面均不得用来确认分支身份」，因此不是删 22 行先验，而是要把「分支来源」从手性翻面枚举换成显式产物物种，同时保住 V4 CSV 路径的向后兼容。涉及面：`dr_completion.py` 361 行 + `dr_models.py` 52 行 + `stereo_smiles.py` 104 行 + `s0_artifact_writer.py:218-242` + `v4_orchestrator.py:1574-1599` 与两处变体循环 + `dr_smiles_renderer.py` 236 行 + `visualizer.py` 的 DR 区块（`:157-170`）。
- 附加事实：`_select_flip_targets` 的呋喃先验对 V5 **双重失效**——V5 工作簿没有 `resolver_provenance` 列，`component_atoms` 恒为 `None`（`:330`），走 `:336` 返回全集；同时 [`furan` 是「allenamide 体系」的成分名]，硝酮体系不适用。

### 1.4　图模型：`graph_builder.py` / `models.py` / `stereo_smiles.py` / `clean_adapter.py`

**`models.py` 现有字段**（`:48-231`）：

| 类 | 字段 | 对 V5 的缺口 |
|---|---|---|
| `GraphNode`（`:48-79`） | `node_id, smiles, state_type, role, charge=0, multiplicity=1, atom_map` | 无「原始 SMILES / 规范形」双存；`role` 是裸字符串（无 precursor/active_species 枚举）；无物种身份键；无原文定位 |
| `GraphEdge`（`:82-124`） | `source, target, forming_bonds, breaking_bonds, ts_type, pathway_id` | 无键级变化字段（`clean_adapter` 的 `order_changed` 在此被**丢弃**，`graph_builder.py:554-556` 只取 forming/breaking）；无计量；无 `step_index`；无每边 `mapping_ref`；无路径类型 |
| `PathwayInfo`（`:127-134`） | `pathway_id, description, stereochemistry` | 无**有序步骤列表**、无候选角色、无化学审核状态、无竞争分组 |
| `MechanismGraph`（`:189-231`） | `reaction_id, reaction_type, cyclo_mode, topology, precursor_type, nodes, edges, pathways, source_data, smiles_atom_mapping, forming_bonds_annotated, dr_completion` | 无 `revision`、无 `species[]` 一等公民、无审核状态 |

**多条独立路径：不支持，且是 bug。** `GraphBuilder.add_dr_pathway`（`graph_builder.py:610-659`）深拷贝后把**全部**边替换成仅带新 `pathway_id` 的副本（`:638-650` 的 `new_graph.edges = new_edges` 只含 dr 副本），主路径边被丢弃 → 一张图里无法并存两条路径。文件头注释与 AGENTS.md 都把它描述为「为每条边添加新的 pathway_id」，与实现不符。

**键编辑可变数量：模型层可容纳（`List[Tuple]` 天然变长），契约层不行。** 三处硬编码 2：`s0_record.py:93`、`atom_mapping.py:560`、`atom_mapping.py:571`（4 个不同原子）；另加 `graph_builder.py:574`/`:586` 把 2 条键机械切成 `[forming[0]]` + `[forming[1:]]`。

**路径类型分类：没有。** `ts_type` 只有 `"concerted"/"stepwise"` 语义；立体/区域/替代机理/副反应的分类无处表达，只有 `PathwayInfo.stereochemistry` 一个自由字符串。

**`stereo_smiles.py`（104 行）**：按 map# 翻 chiral tag 生成分支 SMILES（`:9-72`）。可作**工具**复用，不可作身份来源——它只能生成「另一个立体异构体」，无法生成区域异构（#31 的两个产物实测为**区域异构**：同一分子式 `C27H37NO2Si`，`C–O–N` 连接次序不同）。

**`clean_adapter.py`（408 行）/ `graph_builder.py`（730 行）/ `classifier.py`（369 行）**：`CleanRecord` 只有单 `precursor_smiles`、单 `product_smiles`、`core_bond_changes{forming,breaking,order_changed}`（`:65-70`），`graph_builder._create_nodes` 把 `charge=0, multiplicity=1` 写死（`:481`、`:499`、`:510`），中间体 SMILES 永远返回 `None`（`:516-535`）。**并且这三个文件在 V4 运行时根本未被调用**（`classifier.py` 只被 `__init__.py` 的懒加载表引用，无实际调用方），**且在 `tests/` 下零引用**（`grep` 为空）——即：它们是未接线、无测试覆盖的 V3 遗留形状。把「复用 graph_builder」写进计划前需要知道这一点。

### 1.5　`config/mechanism_templates.yaml` 的 `[3+2]`

条目在 `:122-147`：`intermediate: null`、`steps: 1`、`steps_description` 只有 1 条「协同环加成」、`nodes` 只有 reactants/product、`scan` 五个参数（`3.0/1.8/14/0.5/concerted`）。

**缺**：活性物种定义（硝酮从哪来、哪个组分）、多步（硝酮生成 + 环加成）、竞争路径登记、局部规则（「两条 σ 键」应作为模板局部规则而非全局假设）、路径类型（立体/区域）、按路径区分的 scan 参数。

**最关键的一点：这个文件没有任何代码读取。** 全仓 `grep mechanism_templates` 在 `.py` 中零命中；实际生效的是 `graph_builder.py:46-60` 的硬编码 `CYCLO_MODE_CONFIG`，其中 `"[3+2]": {"steps": 1, "ts_types": ["concerted"]}`。文档说「已有四类模板」在**文件**层面为真，在**契约**层面为假。

### 1.6　`atom_mapping.py::resolve_peb_forming_bonds`

- 签名（`:457-463`）：keyword-only，`atom_map_smiles_path`、`smiles_to_xyz_map_path`、`product_xyz_path`、`allow_legacy_index_space=False` → `PebMappingResult`（`:48-57`：map_space / product_smiles / xyz_0based / xyz_1based + confidence + diagnostics）。
- 前提：① S0 `atom_map_smiles.json` 且带 `product_smiles_idx_space`（`:488-509`）；② S1 `smiles_to_xyz_map.json`（schema `s1_atom_mapping_v1`、高置信、非拒绝来源，`:347-402`）；③ S1 `product_min.xyz`。**必须在 S1 之后**，不能在 compile 阶段跑——与 §4「在生成 PEB 输入前调用」一致，V4 现状即如此。
- 对 V5 的硬墙：`len(forming_bonds) != 2` 直接 raise（`:560-563`）；必须 4 个互不相同的 XYZ 原子（`:571-575`）；元素必须是机重原子且非 H/添加剂（`:577-590`）。
- **三套索引独立保存**：现状是 map#（S0）、product-SMILES idx（S0，`s0_artifact_writer.py:314-321`）、XYZ idx（S1 sidecar → `:405-455`）。三套**都有**，但：跨两阶段两文件、只覆盖**产物侧**、只覆盖**成键**、只覆盖 **2 条**。前体侧 SMILES 下标字段存在但**从未被赋值**——`FormingBondNotation.precursor_smiles_idx`（`models.py:175-178`）在 `s0_artifact_writer.py:173-179` 构造时被省略。`bond_type_precursor/bond_type_product`（`models.py:179-186`）同样从未填过。
- 可复用核心：`:522-558` 的三空间解析（约 40 行）是通用的，参数化键数即可。

### 1.7　`compile_graph(...)` 与校验散件

`compile_graph` / `ReactionGraph` 全仓**不存在**（`grep` 仅命中 V5 文档本身）→ 新增。

校验项盘点：

| 校验项 | 现状 | 定性 |
|---|---|---|
| 分子式 | `utils/molecule_utils.py:37-55` `get_molecular_formula`（AddHs + `rdMolDescriptors.CalcMolFormula`） | **能复用** |
| 规范形/身份 | `molecule_utils.py:16-35` `canonicalize_smiles` | **能复用** |
| 化学内容哈希 | `utils/reaction_identity.py:19-33` `generate_reaction_id` = `sha256(reactant_canon>>product_canon|type|cyclo)`，**不含条件字段** | **能复用骨架**，但 payload 需要加入反应中心/键编辑 → 归「修改」 |
| 哈希基元 | `provenance.py:27` `sha256_of_file`、`:41` `sha256_of_json`、`:48` `canonicalize_forming_bonds_for_hash`、`:208-221` `hash_atom_mapping`、`:224-262` `build_provenance` | **能复用** |
| 原子映射唯一性 | `s0_record.py:236-238`（产物侧重复即 raise）、`:242-251`（通用，但前体侧返回值被丢弃 `:265`） | **能复用（产物侧）**；前体侧需新补 |
| 键级变化 | `FormingBondNotation.bond_type_*` 字段在（`models.py:179-186`）、`graph_builder._get_bond_type` 在（`:391-407`），**都没被调用** | **能复用，需接线** |
| 总电荷 | `grep GetFormalCharge` 全仓 0 命中；`graph_builder` 写死 `charge=0` | **无，需新增** |
| 电子态（多重度） | 同上；`context.RunContext` 有 `charge/multiplicity` 字段（`context.py:98-125`）但**从未被构造**（全仓 0 处 `RunContext(`） | **无，需新增** |
| 可变数量键编辑 | 模型层 `List[Tuple]` 可容纳，但 4 处硬编码 2（见 1.4） | **需修改契约** |
| 结构身份比对 | `utils/identity.py`（714 行）名字极具误导性：全部是 `classify_ts`（`:17-78`）/`classify_int`（`:79-203`）/`classify_minimum`（`:490-523`）等**频率与振动模式对齐**逻辑，**没有**任何结构身份/图同构功能 | **只能当参考（实际用不上）** |
| 键图构建 | `utils/molecular_graph.py:30-75` `build_bond_graph` 由**坐标距离**建图；`:76-108` 连通分量；`:152-189` 找环 | **只能当参考**（基于几何，不是 SMILES 键级） |
| 键对解析 | `utils/cleaner_adapter.py:104-124`（`core_bond_changes` 解析）、`:243-259`（文本对）、`:372-382`（`_collect_mapped_bonds`） | **能复用** |

### 1.8　§4 四条验收项：现有 S0 输入格式能否表达

用工作簿实测（50 行、19 组结构对，与 `data/v5/README.md` 记录一致）：

| 验收项 | 工作簿实际形态（实测） | 现有格式 | 需要什么 |
|---|---|---|---|
| **#3 一条有明确端点的边** | 1 组分 / 1 产物；前体串 `[O-]/[N+](...)=C\C...` 本身就是**分子内硝酮**；分子式 `C20H29NO5` 两端一致 | **需扩展**（图结构可承载 1 边，但输入格式缺映射与键编辑） | 新 importer + `approved_edits`（2 条 σ 键 + 端点角色）。图侧无需新结构 |
| **#31 两条不同产物分支** | 两行（Excel 34/35）**同一前体**、同一分子式 `C27H37NO2Si`、产物 `CON3` vs `N(O2)` 连接不同 → **区域异构** | **不可表达** | `species[]` + 2 条 `pathways[]` 共享 1 个前体物种；`PathwayInfo` 需路径类型（区域）；`stereo_smiles.py` 帮不上（只能翻立体） |
| **#24–28 两个反应物** | 单格点号两组分，其中一个是显式硝酮 `O=C4C=[N+]([O-])...`；产物 1 个 | **不可表达** | `species[]` 拆分 + 每个反应物独立的物种身份；注意 S1 侧现在只有一个 `"variant_id": "precursor"` 任务（`v4_orchestrator.py:345/391/423`），两反应物各自建档是 C 的活，但 P 必须先产出 `species[]` |
| **#33/#34 净变化分层** | #33 `C16H22O5S → C16H23NO5S`（**+N+H**，底物无氮）；#34 `C17H16O5 → C18H19NO5`（**+C+N+3H**） | **不可表达** | 多步图：前体 →（原位生成）→ 活性硝酮 →（环加成）→ 产物；每步独立计量与 `mechanism_scope`/`yield_scope`；外加守恒检查兜底 |
| （附）「缺副产物时不能把主产物复制过去」 | — | **现状违反** | `v4_orchestrator.py:1591` `variant.get("branch_product_smiles") or product_smiles`：分支产物为 `None` 时**回退主产物**，正是文档禁止的行为 |

另需注意：`#2`（两行、差 `H2`）与 `#30`（差 `H2`）在现有 loader 下同样不会报错，只会静默生成一条不守恒主边。

---

## 2　表 A · 复用（直接调用，不写新逻辑）

| 文件:行号 | 对象 | 在 V5 中的用途 | 备注 |
|---|---|---|---|
| `utils/molecule_utils.py:16-35` | `canonicalize_smiles` | 规范形、身份比较 | 直接复用 |
| `utils/molecule_utils.py:37-55` | `get_molecular_formula` | 分子式守恒校验 | 直接复用 |
| `utils/provenance.py:41` | `sha256_of_json` | 图内容哈希基元 | 直接复用 |
| `utils/provenance.py:48` | `canonicalize_forming_bonds_for_hash` | 键集合稳定排序 | 直接复用 |
| `utils/provenance.py:208-221` | `hash_atom_mapping` | 映射块摘要 | 需保证 payload 无条件字段 |
| `utils/provenance.py:224-262` | `build_provenance` | 图 provenance 块 | 直接复用 |
| `utils/json_io.py:13,29` | `write_json_atomic` / `write_text_atomic` | 原子写盘 | 直接复用 |
| `s0_record.py:155-162` | `_split_mapped_reaction` | 映射反应串拆分 | 直接复用 |
| `s0_record.py:165-182` | `_bond_pairs` | 键对 JSON 解析 | 直接复用 |
| `s0_record.py:210-239` | `_build_map_to_product_smiles` | map# → SMILES idx | 直接复用（已被 writer 复用） |
| `s0_record.py:242-251` | `_map_number_to_atom` | map# → idx（通用） | 直接复用，需补前体侧调用 |
| `utils/atom_mapping.py:220-228` | `_coerce_int_pair_list` | 键对强转 | 直接复用 |
| `utils/atom_mapping.py:405-455` | `build_product_smiles_to_xyz` | SMILES idx → XYZ idx | 直接复用 |
| `utils/cleaner_adapter.py:104-124,243-259,372-382` | 键对解析三件 | `approved_edits` 输入解析 | 直接复用 |
| `models.py:172-186` | `FormingBondNotation` | 每键三空间注解载体 | 字段已在，**需接线赋值** |
| `graph_builder.py:391-407` | `_get_bond_type` | 键级前后值 | 直接复用（当前无人调用） |
| `__init__.py:38-48` | 懒加载导出表 | 新模块注册处 | 需追加条目 |

形状参考（**不可直接运行**，无调用方/无测试）：`utils/task_builder.py:20-30` `BranchTaskSpec`（分支任务规格，124 行，全仓无 import）；`clean_adapter.CleanRecord:34-79`。

## 3　表 B · 修改（改既有代码）

| 文件:行号 | 改动性质 | 粗 LOC |
|---|---|---|
| `s0_record.py:66-128` | `load_s0_reaction_record` 泛化：N 条键、多组分、多产物、mapping 缺失时降级为「待核定」而非 raise；保留 V4 严格模式开关 | 80–140 |
| `s0_record.py:98-107` | 守恒/唯一性检查并入（分子式、总电荷、电子态、双端 map 唯一性） | 40–70 |
| `s0_artifact_writer.py:172-216` | `_build_mechanism_graph` 生成多节点多边（species 链）；`forming_bonds` 值域标注修正 | 80–120 |
| `s0_artifact_writer.py:252-259` | `_source_data` 拆分「化学字段」与「标签字段」（否则化学哈希随 yield 变） | 30–50 |
| `s0_artifact_writer.py:173-179` | 补齐 `precursor_smiles_idx` 与 `bond_type_*` | 30–50 |
| `s0_artifact_writer.py:219-242` | `_product_variant_from_branch`/`_variant_id_for_branch` 改由显式产物物种驱动 | 50–90 |
| `models.py:82-124` | `GraphEdge` 增 `bond_edits[]`、`step_index`、`mapping_ref`、`stoichiometry` | 60–100 |
| `models.py:127-134` | `PathwayInfo` 增 `pathway_type` 枚举、`steps[]` 有序列表、`review_status`、`competitors` | 50–80 |
| `models.py:189-231` | `MechanismGraph` 增 `revision`、`species[]` | 40–60 |
| `dr_completion.py:233-308` | `_build_branches` 从「手性翻面枚举」改为「显式产物驱动」；DR 降级为注解 | 80–130 |
| `dr_completion.py:315-336` | `_select_flip_targets` 退出身份判定路径（保留为标注辅助） | 20–40 |
| `dr_completion.py:194-214` | `_extract_component_atoms` 去 `furan` 硬编码 → 通用组分键 | 20–40 |
| `v4_orchestrator.py:1574-1599` | `_load_variants` 去掉 `or product_smiles` 兜底；改读新图物种 | 40–70 |
| `utils/atom_mapping.py:457-614` | `resolve_peb_forming_bonds` 参数化键数与原子数；接受 per-step 映射 | 70–120 |
| `graph_builder.py:638-650` | `add_dr_pathway` 不再覆盖主边（改追加） | 20–40 |
| `graph_builder.py:574,586` | `_create_edges` 去 1+1 机械切分 | 30–60 |
| `config/mechanism_templates.yaml:122-147` | `[3+2]` 补活性物种、多步、竞争路径、局部规则、路径类型 | 60–110 |
| `tests/*`（S0 契约 5 个文件） | 既有断言随契约变更同步 | 120–200 |
| **合计** | **18–22 处修改点，跨 8 个源文件 + 1 个配置 + 测试** | **640–1,070** |

## 4　表 C · 新增（净新代码）

| 拟新增文件 | 内容 | 粗 LOC |
|---|---|---|
| `mechanism_classifier/reaction_graph/model.py` | `ReactionGraph`/`Species`/`Pathway`/`Step`/`BondEdit`/`ReviewStatus` Pydantic v2 模型 + `schema_version` 常量；对应 §3 的 `reaction_graph.v1.json` | 300–420 |
| `mechanism_classifier/reaction_graph/compiler.py` | `compile_graph(structure_candidates, approved_edits, template) -> ReactionGraph`：角色链装配、原文定位、不守恒清单、修订（revision） | 350–520 |
| `mechanism_classifier/reaction_graph/validators.py` | 分子式 / 总电荷 / 电子态（多重度奇偶）/ 双端 map 唯一性 / 键级前后变化 / 可变数量键编辑 | 260–380 |
| `mechanism_classifier/reaction_graph/content_hash.py` | 化学内容哈希（排除条件与标签字段）——把 `reaction_identity.generate_reaction_id` 的骨架升格为图级哈希 | 90–140 |
| `mechanism_classifier/template_loader.py` | `mechanism_templates.yaml` 的 typed 模板 + 局部规则 + 竞争路径解析（当前该 yaml 无人读取） | 150–220 |
| `mechanism_classifier/reaction_graph_writer.py` | `reaction_graph.v1.json` 写入 / 修订时保留旧图与旧证据 | 170–250 |
| `mechanism_classifier/in_situ_species.py` | 前体 → 活性物种（硝酮）解析：最小数据驱动版 120–200；若要 SMARTS 配方版 +180 | 120–300 |
| `tests/test_reaction_graph_*.py` | 新契约测试（不计入生产 LOC） | 300–450 |
| **合计（生产代码）** | | **1,440–2,130** |

---

## 5　§4 验收项覆盖表

| # | 验收项 | 现有 S0 输入格式 | 判定 |
|---|---|---|---|
| 1 | #3 编译一条有明确端点的边 | 单组分单产物可放行，但缺映射/键编辑输入源 | **需扩展** |
| 2 | #31 保留两条不同产物分支 | 单产物 + 单主边；`add_dr_pathway` 覆盖边 | **不可表达** |
| 3 | #24–28 保留两个反应物 | 点号串进 S0 后仍是单一「前体」，无 `species[]` | **不可表达** |
| 4 | #33/#34 净变化经活性物种分层 | 无物种层、无多步、无守恒检查（会静默通过） | **不可表达** |
| 5 | 缺副产物时不得复制主产物 | `v4_orchestrator.py:1591` 正在回退主产物 | **现状违反** |
| 6 | 条件/标签变化后化学内容哈希不变 | `source_row_hash` 为整行哈希且进签名（`s0_record.py:108-110,45-63`）；`mechanism_graph.json` 内嵌整行（`s0_artifact_writer.py:252-259`） | **不可表达** |

---

## 6　「文档描述 × 代码实际」不一致清单

1. **§4「`config/mechanism_templates.yaml` 已有四类模板」** —— 文件层面为真（四类齐全，`:11-147`），**契约层面为假**：全仓无任何代码读取该 yaml（`grep mechanism_templates` 在 `.py` 中零命中）；实际生效的是 `graph_builder.py:46-60` 的硬编码 `CYCLO_MODE_CONFIG`。故「[3+2] 默认一步协同」的实现位置是硬编码字典，而非配置。
2. **§4 未提及 `_source_data` 的副作用** —— 文档只说「还会带入整行」，实际是把 yield/dr/温度等全部标签写进 `mechanism_graph.json`，并使 `source_row_hash`（整行 sha256）进入 checkpoint 签名。**这直接违反 §4 自己的验收项 #6**。
3. **§4 把 `dr_branch_plan`/`mechanism_graph` 当作可迭代对象** —— 实际这两个 JSON 在运行时**无人读取**（除 `utils/layout_contract.py:29-31` 的清单和 `rph_benchmark/dft_theory/stages/migrate.py:287,348-350` 的文件搬运）。图模型是「只写不读」的产物：改动风险低，但也意味着新字段没有下游验证。
4. **`s0.dr_completion.enabled` 这个配置开关不存在** —— 仅出现在 `dr_completion.py:80,103` 的 docstring；`config/defaults.yaml` 无该键（`grep` 零命中），`write_s0_artifacts` 无条件调用 `build_dr_branch_plan`（`s0_artifact_writer.py:49-53`），`build_disabled_dr_branch_plan` 只在异常兜底时可达。
5. **§4「读取 trusted CSV」与 V5 数据格式不兼容（最大隐含缺口）** —— 工作簿 11 列（DOI/编号/底物/产物/温度/溶剂/浓度/试剂/时间/产率/dr），**没有 `rxn_smiles_mapped`、没有 `mechanistic_forming_bonds`、没有 `mapping_trusted_for_mechanistic`**。这三个恰是 `load_s0_reaction_record` 的强制输入（`s0_record.py:82,85,92`）。而仓库内没有任何映射器（`grep rxnmapper|rdChiral|MCES` 零命中）。因此 `compile_graph(..., approved_edits, ...)` 的 `approved_edits` **来源在计划中未定义**——这是工作量区间的主要不确定项。
6. **§4「原子映射号、SMILES 下标和 XYZ 下标独立保存」** —— 三套都在，但跨两阶段两文件，且只覆盖**产物侧、成键、2 条**；前体侧 SMILES 下标字段（`models.py:175-178`）与键级字段（`:179-186`）从未被赋值。
7. **§4「两条新 σ 键留作该模板的局部规则」** —— 现状是**管线全局硬假设**，出现在 4 处跨 3 个文件：`s0_record.py:93`、`atom_mapping.py:560`、`atom_mapping.py:571`、`graph_builder.py:574/586`。不是「模板局部」。
8. **`graph_builder.py` / `clean_adapter.py` / `classifier.py`（共 1,507 行）是未接线、零测试覆盖的 V3 遗留** —— `models.py` 的设计意图仍可参考，但「复用 graph_builder 的图构建」实际上等于「启用一段没人跑过、没有测试的代码」；`graph_builder.py:610-659` 的 `add_dr_pathway` 覆盖主边即是未被测试发现的具体缺陷。
9. **`utils/identity.py`（714 行）名不副实** —— 目录 AGENTS.md 称其为「Structure identity / canonical comparison」，实际全是频率/振动模式对齐（`classify_ts`/`classify_int`/`classify_minimum`），无结构身份功能。做校验时**不要**把它当作可复用件。

---

## 7　工作量结论

### 7.1　LOC

| 类别 | 区间 |
|---|---|
| 新增（生产代码，7 个模块） | **1,440 – 2,130 LOC** |
| 新增（测试） | 300 – 450 LOC（另计） |
| 修改（8 个源文件 + 1 配置 + 测试同步） | **640 – 1,070 LOC** |
| **合计（不含测试）** | **≈ 2,100 – 3,200 LOC** |

### 7.2　修改点数量

**18–22 处**，跨 8 个源文件（`s0_record.py`、`s0_artifact_writer.py`、`models.py`、`dr_completion.py`、`graph_builder.py`、`v4_orchestrator.py`、`utils/atom_mapping.py`、`config/mechanism_templates.yaml`）+ 5 个既有 S0 测试文件。

### 7.3　人力估算（1 名熟悉该仓库的 Python/RDKit 工程师）

| 工作包 | 人日 |
|---|---|
| 新模型 + `compile_graph` + 校验器 + writer（1.44k–2.13k LOC，含自测与评审） | 12 – 18 |
| 既有代码修改（0.64k–1.07k LOC，跨 8 文件，必须保 V4 回归全绿） | 5 – 9 |
| 与 C/F/T 的契约对齐（M0 冻结样例、`reaction_graph.v1.json` schema 三方互认） | 2 – 3 |
| 化学审核与映射核定（19 组结构对，人工，P 侧只提供工具与核对清单） | 3 – 5（不可压缩） |

| 情形 | 人日 | 前提 |
|---|---|---|
| **乐观** | **15** | `approved_edits` 由化学家按 YAML/CSV 直接给出；V4 回归一次过；#31 区域异构判定一次到位 |
| 中位 | 20 – 22 | 常规返工 |
| **悲观** | **30** | 映射生成落到 P 头上（须自建或用外部 mapper）；#33/#34 原位物种路径反复；V4 兼容层需要双写期 |

**注意**：上述人日**不含**真实 QC 作业（属 C 线）、**不含**工作簿 importer（属 T 线）、**不含** DSH 内的 `rph-p compile` CLI 封装（约 1–2 人日，可后置）。

### 7.4　置信度

| 判断 | 置信度 | 依据 |
|---|---|---|
| 现状描述（八项核实结论） | **高** | 逐行读源码，每项有行号；工作簿以 openpyxl 只读实测 |
| 复用/修改/新增三分类 | **中高** | 除 `rph_benchmark/` 全包未通读，其余均 grep 交叉验证 |
| LOC 区间 | **中**（±40%） | 按模块拆分估算，未做原型 |
| 人日区间 | **中低**（±50%） | 主要不确定性是 `approved_edits` 是否算 P 的活——这是**范围决定**，不是代码事实 |

---

## 8　未核实（明确标注，不作推断）

1. `mechanism_templates.yaml` 是否被**仓库外**的 `RPH_Postprocess` 读取——只 grep 了本仓库 `.py`。
2. `rph_benchmark/` 全包对 S0 图的消费面——只定位到 `dft_theory/stages/migrate.py` 的文件搬运，未通读该包其余模块。
3. V5 工作簿的 50 行是否已在别处被导入成 trusted 格式 CSV——仓库内只有 `data/v5/*.xlsx`，未发现对应 CSV。
4. 工作区 `config/defaults.yaml`、`tests/test_fidelity_profile.py`、`tests/test_v4_protocol_contract.py` 的未提交改动内容与意图（`git status` 显示已修改；不属 P 线，未读）。
5. 19 组结构的**化学正确性**（区域/立体归属、原位物种是否成立）——本审计只做分子式守恒与 SMILES 级比对，化学指认须化学家。
6. `#31` 两个产物是否确为区域异构（我按 `C–O–N` 连接次序与同分子式推断），**未做图同构的严格判定**。
7. 真实 ORCA/CREST/PEB 能否跑通上述图（属 C 线，本审计按要求未运行任何真实作业）。
