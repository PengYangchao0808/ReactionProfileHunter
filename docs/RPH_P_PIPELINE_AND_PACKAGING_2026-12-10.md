# RPH-P 处理流程与独立打包评估（2026-12-10）

> **文档性质**：现状审计 + 流程冻结建议 + 优化清单。本文只描述与评估，不改代码。
> **证据口径**：RPH 工作树（`HEAD=0689c7c` + 2026-12-10 未提交重构 WIP）、今日在本机执行的
> smoke / pytest / cProfile / wheel 内容检查、仓库内已签收文档。
> **范围**：以 **RPH-P Minimal V1.0（六工具）** 为主体；V5.2 legacy（`map` / `compile
> --candidates --edits`）作为对照单列。RPH-C/F/ML/Service 只写到交接边界为止。

---

## 0. 结论摘要

1. **代码边界上，RPH-P 已经是一个自洽的包**：六工具确定性、无 LLM/网络/QC/子进程，
   运行期只依赖 `rdkit` + `pyyaml` + 标准库，规则是随包分发的 YAML；它不 import
   `rph_service`，也不 import C/F/ML 的实现模块。
2. **发行边界上，它还不是一个可以直接 `pip install` 的独立包**。硬缺口只有四个：
   - **import 命名空间**：代码位于 `rph_core.v5.mechanism`，与 RPH 主发行共享同一个
     `rph_core` 包路径，第二个 distribution 不能安全地重复拥有它；
   - **契约模块**：24 个符号来自 `rph_core.v5.contracts`（45 KB，P/C/F/ML 共用），
     该模块目前既不属于 Tier-0 内核，也没有 P 专用子集；
   - **运行层与默认配置**：`write_guard`/`service_lock` 在 `rph_core.utils`，
     `compile` 的 `energy_unit` 读源码树相对的 `config/defaults.yaml`；
     legacy `map` 还依赖未随 wheel 分发的 `config/mechanism_templates.yaml`；
   - **发行元数据**：没有独立版本号、独立 pyproject、独立 wheel smoke/CI 与独立测试夹具。
3. **不建议现在拆仓库，也不建议复制一份 `contracts.py`**。正确顺序是：
   先在隔离 venv 做 **P-only wheel 探针**（只验证 L1 行为，不与主发行共装），
   再把 `reaction_graph.v1` 契约上移到 Tier-0，然后落 `rphp` 顶层包并保留
   `rph_core.v5.mechanism` 薄转发，最后才决定是否拆仓。
   预计 **6–8 人日**（P2/P3 合并可压到 3–4 天），详见 §7。
4. **优化优先级已经很清楚**：单条 record 目前 178 ms（中位），其中 **约 85% 的时间在
   YAML 解析**——每条 record 触发 **21 次 YAML 解析**（20 次规则文件 + 1 次
   `defaults.yaml`），而真正需要的规则文件只有 5 个。先做规则/配置缓存与按 kind 预过滤，
   预计单例可降到 40–70 ms 量级（待实测），这是投入产出比最高的一刀。

---

## 1. “独立包”的判定：逐级拆开看

### 1.1 先定义“独立”

“独立包”在工程上有四种强度，混在一起讨论会得出互相矛盾的结论：

| 级别 | 含义 | 判定标准 |
|---|---|---|
| **L0 代码边界** | 可以脱离 service/C/F/ML 单独 import 和运行 | 无反向依赖、无隐式全局状态、规则随包 |
| **L1 可独立安装** | 一个 wheel 只装 P 就能跑六工具 | 干净 venv、源码树不可见、仅声明依赖、包数据完整 |
| **L2 可独立版本化/发布** | 自己的版本、pyproject、CI、测试夹具、wheel smoke | 版本矩阵、契约兼容声明、发布门 |
| **L3 独立仓库** | 单独 Git history / release cadence / owner | 第二个真实外部消费者 + 独立发布需求（Runbook 8.1/9.3） |

### 1.2 关键条件复核（按此前确定的关键逐条对照）

| 关键条件 | 现状 | 证据 |
|---|---|---|
| **K1 纯函数内核**：无 LLM、无网络、无 QC 子进程、无时钟/随机 | ✅ 成立 | `rph_core/v5/mechanism/**` 无 `subprocess`/`socket`/`requests`/`openai`；六工具签名与 `run_record` 都是 Mapping in/out；`validate` 显式 deep-copy、不写时间戳 |
| **K2 依赖面小**：只需 RDKit + YAML | ✅ 基本成立 | mechanism 内无 `numpy` 引用；运行期直接 import 只有 `rdkit`、`yaml` 和 `rph_core` 内部模块 |
| **K3 规则即数据**：规则 YAML 随包、可版本化、内容哈希 | ✅ 成立 | 5 个 YAML（734 非空行）在 `minimal/rules/`；wheel 4.0.1 实测包含全部 5 个 YAML + README；`RULE_SET_VERSION=rph-p-minimal-rules-1.0.0`；`rules.rule_content_hash` |
| **K4 契约独立**：I/O schema 有版本、可被第三方引用 | ⚠️ 部分成立 | 8 个 `*.v1` schema + 校验器齐全，但定义在 `rph_core.v5.contracts`（与 C/F/ML 共用），不是独立发行物 |
| **K5 发行独立**：独立 distribution / 版本 / 入口 / 数据 | ❌ 未成立 | RPH-P 没有自己的 distribution：当前随 `reaction-profile-hunter 4.0.1` 发行，`rph-p` 是它的 console script；`rph_core.version.__version__` 是主发行单一版本（Tier-0 的 `acp-*` 有独立 0.1.0，但不包含 P） |
| **K6 至少两个真实消费者** | ✅ 基本成立 | ① `rph-c` 通过 `compat.project_reaction_graph` 消费 `reaction_graph.v1`；② ACP 通过 `rph-p export-acp` 消费 `rphp.acp-snapshot.v1`（⚠️ 该模块尚未提交，见 §2.2 与 §5.1） |

**判定**：K1–K3 已经成立，K4 是唯一的技术硬结，K5 是发行工程，K6 已够格但
ACP 侧消费尚未进入版本化验收。因此：

- 问“**代码上能不能独立**”：**能**，而且边界已经相当干净。
- 问“**今天能不能发一个 `rphp` 独立包**”：**还不能**，差 §7 的 7 项。
- 问“**要不要现在拆仓库**”：**不要**（Runbook 原则：package ≠ Git repo；T01 未完成前不搬目录）。

### 1.3 四个硬缺口的准确内容

**(1) 命名空间冲突（最容易被低估）**

六工具的 import 根是 `rph_core.v5.mechanism`。如果新建一个 distribution 仍然打包
`rph_core/...`，那么它与 `reaction-profile-hunter` 会同时拥有 `rph_core` 包路径：
两个 wheel 安装到同一 site-packages 时会互相覆盖/冲突，卸载其一会破坏另一个。
这正是 Tier-0 三个内核都使用**顶层独立包名**（`acp_contracts` 等）的原因，
也是 `packages/acp-chem-core/pyproject.toml` 用 `package-dir = {"" = "../.."}` 只映射
顶层包、而不切片子包的原因。

结论：P 若要独立发行，必须拥有一个新顶层包（建议 `rphp`），
`rph_core.v5.mechanism` 在兼容窗口内退化为薄转发（与 `rph_service.write_guard.py` 同一模式）。

**(2) 契约模块**

mechanism 对 `rph_core.v5.contracts` 的符号依赖共 24 个（实测 grep）：

```
canonical_json  content_hash  ContractError  FILE_REACTION_GRAPH  GRAPH_HASH_EXCLUDE_KEYS
hash_json  IdentityConflict  PATHWAY_KINDS  read_json  read_json_mapping  require_keys
require_mapping  require_sequence  REVIEW_STATUSES  SCHEMA_REACTION_GRAPH  sha256_file
SPECIES_ROLES  stable_id  utc_now_iso  V5_VERSION  validate_reaction_graph
validate_schema_version  validate_standard_state_declaration  write_json
```

其中真正属于“RPH-P 自有”的只有极小一部分（record/inspection/species/core/dissipation/
completed/validation 七个 schema 与两个图哈希），其余（`reaction_graph.v1`、roles、
`V5_VERSION`、`write_json`/`read_json`）是 P 与 C/F/ML 的**共享契约**。
把整个 `contracts.py` 复制进 P 包会制造第二份真相，直接违反 T04 的单一契约源原则；
正确做法是把共享子集上移到 `acp-contracts`（T04-A），P 只依赖内核。

**(3) 运行层与默认配置**

| 依赖 | 用途 | 现状 | 独立化处置 |
|---|---|---|---|
| `rph_core.utils.write_guard` → `service_lock` | C-3 写保护（CLI 不写 live service 数据根） | stdlib-only，151+261 行，无状态 | 需要一个归属：随 P 分发（复制不可取）或上移到共享 runtime 内核 |
| `rph_core.utils.atom_mapping` → `file_io`/`path_compat` | 仅 legacy `peb_inputs` 使用 | 与 minimal 六工具无关 | minimal-only 发行可排除；CLI 需 lazy import |
| `rph_core.utils.json_io` | 仅 legacy `peb_inputs` 使用 | 1.5 KB | 同上 |
| `rph_core.utils.config_loader` | `compile` 读 `v5.units.energy` | 源码树相对路径；缺失时**静默**回落 `hartree` | 改为包内常量或 `acp_chem_core.units`，消除静默回退 |
| `config/mechanism_templates.yaml` | legacy `map`/`compile` 模板 | **不在 wheel 内**（实测 zip 无 `config/`） | 要么打进包数据，要么在独立发行中明确 legacy 不在范围内 |
| `config/defaults.yaml` | 同上（units） | **不在 wheel 内** | 同上 |

**(4) 发行元数据与验收资产**

| 项 | 现状 |
|---|---|
| distribution 名称/版本 | `reaction-profile-hunter 4.0.1`（主发行单一版本；Tier-0 内核各自 0.1.0，但不含 P） |
| console script | `rph-p = rph_core.v5.mechanism.cli:main`（与 C/F/ML/serve 同一 pyproject） |
| 测试 | 10 个 `tests/test_rph_p_*.py`；依赖 `tests/rph_p_fixtures/` 与仓库根 `conftest.py` |
| CI | 只跑 architecture/packaging + 4 个 V4 文件；RPH-P 套件不在 CI |
| wheel smoke | 已有 `tests/tools/wheel_cli_smoke.py`，但 P 档只验了 `inspect`，未验 `map`/`export-acp` |

---

## 2. RPH-P 是什么：两代实现与代码地图

### 2.1 两代实现必须分开看

| | **V5.2 legacy graph builder** | **Minimal V1.0 六工具（主体）** |
|---|---|---|
| 入口 | `rph-p map`、`rph-p compile --candidates/--edits` | `inspect / transform / identify / dissipation / compile --minimal / validate / run / export-acp` |
| 输入 | `structure_candidates.v1` + `approved_edits.v1`（人工/审计批准） | `rph_p_record.v1`（结构记录，PREDICT 或 EXPLAIN） |
| 核心 | 确定性图搜索 mapper（RXNMapper 替代）+ 模板校验 + 图编译 | 规则驱动：诊断→恢复→反应中心枚举→耗散→编译→独立审计 |
| 规则来源 | `config/mechanism_templates.yaml`（repo 相对） | `minimal/rules/*.yaml`（包内数据） |
| 产物 | `reaction_graph.v1.json` | 六个中间契约 + `reaction_graph.v1` 自动投影 + receipt |
| 现状 | 兼容保留，默认行为不变 | 已签收（Waves 0–3/5），真实数据 L2 部分通过 |

两代共享 `reaction_graph.v1` 这一下游契约，但**不共享代码路径**；独立打包时应明确
“P 的范围是否包含 legacy”。本文默认 **minimal 为主体、legacy 为兼容面**。

### 2.2 代码地图（17,063 非空行）

| 模块 | 行数 | 职责 | 外部依赖 |
|---|---:|---|---|
| `minimal/models.py` | 2,134 | schema/哈希/ID/校验/状态语义 | `contracts` |
| `minimal/validate.py` | 2,067 | 独立重放审计（契约/物种/化学/完整图四层） | `models`, `molecule` |
| `minimal/transform.py` | 1,469 | 有界缺失物种恢复（缩合/氧化/直通） | `inspect`, `molecule`, `rules` |
| `minimal/inspect.py` | 1,254 | 记录诊断、角色/元素/电荷/自旋平衡、候选规则 | `molecule`, `rules` |
| `minimal/acp_snapshot.py` | 1,003 | EXPLAIN 批 → `rphp.acp-snapshot.v1`（**未提交**） | `molecule` |
| `minimal/dissipation.py` | 1,027 | 三阶段六类一阶耗散枚举 | `molecule`, `rules` |
| `minimal/compile.py` | 903 | 二分图 + compute/feature/model 三份 spec | `dissipation`, `models` |
| `minimal/molecule.py` | 897 | canonical SMILES/AtomUID/成键重放/等价签名 | RDKit |
| `minimal/center.py` | 850 | 族无关反应中心执行器（site/regio/stereo 枚举） | `molecule`, `rules` |
| `minimal/compat.py` | 517 | 单向投影到 `reaction_graph.v1` | `models` |
| `minimal/api.py` | 421 | 六工具冻结签名 + `run_record` 批处理 | 各实现模块 |
| `minimal/rules.py` | 138 | 规则信封、内容哈希、目录加载 | `yaml` |
| `cli.py` | 624 | `rph-p` 全部子命令、退出码、写保护 | `api`, `minimal_api` |
| legacy：`mapping.py` 1,079 + `compile.py` 851 + `checks.py` 898 + 其余 919 | 3,747 | V5.2 图构建/模板校验/PEB 输入 | `atom_mapping`, `templates` |

> 行数为**非空行**（`Get-Content | Measure-Object -Line`），与总行数相差空白行；
> minimal 模块合计 12,692 行，`cli.py` 624 行为两代共用。

规则资产：`nitrone_3_2.yaml`（`nitrone_3_2_direct@1.0.0`，verified）、
`oxyallyl_4_3.yaml`（`oxyallyl_4_3_furan@0.9.0`，核心步 verified / 活化接口 provisional）、
`activation.yaml`、`postprocessing.yaml`、`dissipation.yaml`。

### 2.3 对外契约清单

| Schema | 生产者 | 消费者 | 说明 |
|---|---|---|---|
| `rph_p_record.v1` | 上游构建器（E→P 的 PredictInput/record_builder）或数据集脚本 | P | 输入记录；PREDICT 白名单强制 |
| `rph_p_inspection.v1` | inspect | transform / 人审 | 诊断报告 |
| `rph_p_species_candidates.v1` | transform | identify | 活性物种与候选 |
| `core_reaction_graph.v1` | identify | dissipation / compile / validate | 核心反应图（权威） |
| `dissipation_spec.v1` | dissipation | compile | 外围耗散 |
| `completed_reaction_graph.v1` | compile | validate / 下游 | 完整二分图 + 三份 spec |
| `rph_p_validation.v1` | validate | 投影门 / 人审 | 独立审计报告 |
| `reaction_graph.v1` | compat（投影） | RPH-C/F/ML | 唯一下游图契约 |
| `projection_receipt.v1` | compat | 审计 | 投影回执（无时间戳/无 run id） |
| `rphp.acp-snapshot.v1` | `export-acp` | ACP | 数据/几何指针，不含渲染资产 |

---

## 3. 完整处理流程（S0–S8）

### 3.1 总览

```mermaid
flowchart TD
    A["S0 记录构建<br/>rph_p_record.v1"] --> B["S1 inspect<br/>诊断/平衡/缺物种"]
    B --> C["S2 transform<br/>有界恢复活性物种"]
    B -.->|"非 READY：记诊断，仍继续"| X["unresolved.jsonl"]
    C --> D["S3 identify<br/>site/regio/stereo 枚举"]
    D -->|READY| E["S4 dissipation<br/>三阶段六类损失"]
    D -->|非 READY| X
    E --> F["S5 compile<br/>二分图 + 三份 spec"]
    F --> G["S6 validate<br/>独立重放审计"]
    G -->|valid| H{"S7 6.6 投影门"}
    G -->|invalid| X
    H -->|通过| I["reaction_graph.v1<br/>+ projection_receipt.v1"]
    H -->|不通过| X
    I --> J["RPH-C obligations"]
    I --> K["RPH-F features"]
    I --> L["ACP snapshot<br/>(export-acp)"]
```

单条记录的主链是 **S1→S2→S3→S4→S5→S6→S7**；`S0` 在上游，
`S8`（C/F/ML/ACP）只消费投影产物。批处理里**只有 S3 是硬门**：S1/S2 非 READY
只记 `unresolved`，链条仍继续（恢复可能把记录救回来）；S3 非 READY 才**短路**，
只写已产出的工件 + `unresolved.jsonl` + 投影未解决原因，不伪造耗散/完整图。

### 3.2 S0 — 输入记录构建（E → P 边界）

| 项 | 内容 |
|---|---|
| 契约 | `rph_p_record.v1`；必填 `record_id`、`reaction_type`、`compounds` |
| 枚举 | `mode ∈ {predict, explain}`；`reaction_type ∈ {nitrone_3_2, oxyallyl_4_3}`；`activation_mode ∈ {DIRECT, OXIDATION, CONDENSATION}` |
| 化合物 | 每条 `{role, smiles}`；role ∈ V5 species roles；可选 `formula/charge/multiplicity/label/aliases/participant_id/source_role` |
| PREDICT 白名单 | 只允许输入侧字段；出现 `products/byproducts/outcome/yield/...` 抛 `PredictInputLeakage`（`predict_input_leakage`）；PREDICT 记录不得含 `product`/`byproduct` 角色 |
| EXPLAIN | 可带 `observed`（产物/副产物/收率等）；若提供 `derivation` 块，则其 `research_mode` 必须为 `explain` 且 `source_reaction_id` 必填（规则 B2） |
| 派生块 | `derivation = {research_mode, input_digest, source_reaction_id?}`；PREDICT 的 digest 只哈希白名单化学字段，改产物/收率不会改变 digest |
| 代码 | `models.validate_record` (`models.py:1564`)、`record_input_digest` (`:1613`)、`_validate_predict_whitelist` (`:1473`) |

**设计要点**：PREDICT 与 EXPLAIN 走同一套物种构造、规则选择和状态语义，只有
“是否比较观测端点”不同；这保证预测/解释的化学一致（Wave-2 已验收）。

### 3.3 S1 — `inspect`：诊断，不发明化学

| 项 | 内容 |
|---|---|
| 输入 | `rph_p_record.v1`（路径或 mapping） |
| 做什么 | ① 校验记录；② 每个 declared compound 重建为 `Species`（canonical isomeric SMILES、`species_id`、AtomUID）；③ 计算元素/电荷/自旋平衡；④ 角色完整性；⑤ 缺失物种/候选恢复规则；⑥ 覆盖率 |
| 不做什么 | 不恢复活性物种、不猜产物、不追任意缺失分子；元素差只在命中候选 transform 的 leaving species 时才报“疑似缺失试剂” |
| 状态 | 优先级判定：`INVALID`（结构无法解析/内部不一致）> `UNSUPPORTED`（无匹配 transform 规则 / EXPLAIN 平衡有未解释缺口）> `NEEDS_COMPLETION`（有可恢复缺口）> `REVIEW_REQUIRED`（歧义/平衡不闭合）> `READY` |
| 输出 | `inspection.json`：`components/balance/roles/missing/candidate_rule_ids/diagnostics/coverage` |
| 诊断码 | `INVALID_STRUCTURE`、`ELEMENT_DIFFERENCE`、`MISSING_ROLE`、`MISSING_ACTIVE_SPECIES`、`SUSPECTED_MISSING_REAGENT`、`NO_COMPATIBLE_RULE` 等 |
| CLI | `rph-p inspect record.json --mode explain [--out f|dir]`；退出码：READY/NEEDS_COMPLETION→0，其余→3 |
| 代码 | `minimal/inspect.py:1099`；状态判定 `:1289` |

### 3.4 S2 — `transform`：有界恢复

| 项 | 内容 |
|---|---|
| 输入 | record + inspection（未给则内部先跑 inspect） |
| 规则 | `kind: transform`，分 `activation`（自动选择）与 `postprocessing`（必须显式 `--rule`，V1.0 只登记不执行） |
| 执行器 | `direct_passthrough`（DIRECT 已声明活性物种）、`condensation_water`（羟胺+醛→硝酮+水，保留原子来路）、`oxidation_dehydrogenation`（需声明氧化剂，否则保持 NEEDS_COMPLETION）、`unsupported` |
| 关键保证 | 恢复的活性物种与核心规则的 `species_id` **内容一致**；PREDICT 不读结果化学；EXPLAIN 不猜产物；同输入逐字节可复现 |
| 状态 | READY / NEEDS_COMPLETION / REVIEW_REQUIRED / UNSUPPORTED / INVALID（角色缺失、产物不平衡、无法构造） |
| 输出 | `species_candidates.json`：`candidates/role_assignments/recovery/alternatives/coverage/rules/observed` |
| CLI | `rph-p transform record.json --mode explain [--rule ID] [--inspection f] [--out ...]` |
| 代码 | `minimal/transform.py`；主入口与状态 `:376`、`:865`、`:1195` |

**原子来路**：恢复物种的 `extras.atom_provenance` 记录“哪个前体原子变成哪个产物原子”，
这是后续审计“未授权骨架改变”的依据之一。

### 3.5 S3 — `identify`：族无关反应中心枚举

| 项 | 内容 |
|---|---|
| 输入 | `species_candidates.v1` |
| 规则 | `kind: core`（当前 2 条：硝酮 [3+2]、氧烯丙基 [4+3] 呋喃去芳构化） |
| 枚举 | 每个候选的每个唯一 SMARTS 匹配；分子间配对（molecularity 含 2）与分子内位点（含 1，同一物种不重叠原子）；dipolarophile 的 `identity/swapped` 取向（受 `regio.allowed_orientations` 过滤）；每个 `stereo.modes` 独立成路径 |
| 化学 | 按规则内容施加成键/断键/键级/电荷变化；对每个 step 从反应物独立重放构造产物；元素/电荷守恒；芳香性按需清标记后 sanitize |
| 去重 | 同产物且 automorphism 等价签名相同的路径折叠，记 `degeneracy`；同产物不同进攻路径**保留为独立路径**（C 侧因此得到独立 TS 工单） |
| EXPLAIN | 额外匹配观测产物，记 `evidence.match ∈ {exact, connectivity, none}`；无匹配→`REVIEW_REQUIRED` + `PRODUCT_MISMATCH`，且只保留匹配路径 |
| 状态 | `READY`；无路径→`UNSUPPORTED`（全部尝试无效则 `INVALID`）；EXPLAIN 不匹配/无观测→`REVIEW_REQUIRED` |
| 输出 | `core_graph.json`：`species/steps/pathways/rules/core_graph_hash`，`coverage` 记录未支持位点 |
| CLI | `rph-p identify species_candidates.json --mode ...`；仅 READY→0 |
| 代码 | `minimal/center.py:443`；状态 `:770` |

### 3.6 S4 — `dissipation`：一阶外围损失

| 项 | 内容 |
|---|---|
| 输入 | core graph + inspection + species_candidates（bundle 可用路径引用） |
| 分类 | Stage 1 `GENERATION_LOSS` / `PRECURSOR_DEGRADATION`；Stage 2 `ACTIVE_SPECIES_LOSS` / `NON_CORE_COMPETITION`；Stage 3 `PRODUCT_DEGRADATION` / `REVERSE_PROCESS` |
| 证据等级 | `EXPLICIT_EDGE`（有守恒的显式边）/ `HYPOTHETICAL_EDGE`（pending）/ `EFFECTIVE_CHANNEL`（只记描述符槽） |
| 计算等级 | `DESCRIPTOR_ONLY` / `NO_COMPUTE`；核心路径才是 `FULL_CORE_PES` |
| 掩码 | `direct_activation_closes_generation_loss`（DIRECT 时 true）、`one_count_per_loss=true`、`active_stages`、`masked_stages`、`stage_loss_types` |
| 状态 | `READY`（无未知过程）/ `REVIEW_REQUIRED`（覆盖不全） |
| 输出 | `dissipation.json`：`edges/masks/coverage/rules` |
| CLI | `rph-p dissipation bundle.json`（bundle 内可写路径字符串） |
| 代码 | `minimal/dissipation.py:555`；状态/掩码 `:985–1019` |

### 3.7 S5 — `compile`：完整图与三份下游规格

| 项 | 内容 |
|---|---|
| 输入 | core graph + dissipation + species_candidates |
| 图 | 物种节点 + 反应节点（`core_cycloaddition` / `precursor_activation` / `postprocessing` / `dissipation`），方向、计量、路径/边引用闭合 |
| compute_spec | 每个 approved 核心路径一条 `FULL_CORE_PES`，固定四类 job：`peb_scan`→`ts_opt`→`frequency`→`irc`；外围通道 `DESCRIPTOR_ONLY`/`NO_COMPUTE` |
| feature_spec | 按 role 的物种特征槽 + 每路径描述符槽 |
| model_spec | `Y_base = P_target × exp[-(L1+L2+L3)]`、`Ls = ms·softplus(bs+wsᵀzs)`；固定三阶段；denominator sets（不同反应物参考态**不合并**）；masks；参数名；evaluation protocol |
| 状态 | `READY`；核心非 READY/耗散缺失/路径覆盖不全/denominator 分组>1/无 FULL_CORE_PES→`REVIEW_REQUIRED`；核心 INVALID→`INVALID` |
| 自证 | `validation` 只写占位 `{status, report_id: null}`，**不自我签收** |
| 输出 | `completed_graph.json` + `completed_graph_hash` |
| CLI | `rph-p compile --minimal bundle.json` |
| 代码 | `minimal/compile.py:773`；compute spec `:533`；model spec `:698`；units `:206`；状态 `:876` |

### 3.8 S6 — `validate`：独立审计

| 项 | 内容 |
|---|---|
| 输入 | core 或 completed graph |
| 独立性 | 不 import 任何生产者（center/inspect/transform/dissipation/compile）；从 payload 重新用 RDKit 构分子、独立 RWMol 重放成键、对称容忍的片段 canonical 比较 |
| 四层 | 契约（schema/hash/graph id/core 嵌入）→ 物种（identity/formula/charge/multiplicity/AtomUID/atom map）→ 核心化学（重放、守恒、键变语义、旁观骨架/立体、引用完整性）→ 完整图（引用闭合、compute 覆盖、denominator、冻结 model spec、证据诚实性、one-count-per-loss、无自证） |
| 容错 | 坏图不抛异常，变成 failing check；只有非图输入抛 `ContractError` |
| 输出 | `validation.json`：`checks/path_replays/errors/warnings/coverage`；`valid = 无 fail`，`status = READY|INVALID` |
| CLI | `rph-p validate graph.json`；`valid=false`→3 |
| 代码 | `minimal/validate.py:2185`（状态汇总） |

已知审计边界（代码注释自述）：图只带规则*引用*不带规则*内容*，因此“键变是否在规则
声明的反应中心内”无法仅凭图判定；`charge_changes` 契约修订 2 才进入哈希；耗散边的
`kind/loss_type` 不进入完整图，只能通过 evidence-state/job-class 间接校验。

### 3.9 S7 — 6.6 投影门（P → C 的唯一桥）

只有**同时**满足以下五条才投影（`minimal/api.py:378`）：

1. `status == "READY"`；
2. `validation.valid == true`；
3. `validation.status == "READY"`；
4. `validation.graph_id == completed.graph_id`；
5. `validation.graph_hash == completed.completed_graph_hash`。

通过后：`compat.project_reaction_graph` → `reaction_graph.v1` + `projection_receipt.v1`；
否则写 `projection` unresolved（带 `PROJECTION_UNRESOLVED` 诊断），**不写兼容图**。

投影规则（`minimal/compat.py:416`）：只投影 approved 路径；AtomUID → 1-based atom map；
每条最小路径 → 一条 legacy 路径（独立 `pathway_id`/`step_id`，保证 TS 工单不合并）；
外围物种不进核心投影；带 `derivation`、`mechanism_review_status=machine_candidate`、
每步 `stoichiometry`（D-023）与显式 `standard_state`（D-022）。

### 3.10 S8 — 下游交接（只写边界）

| 消费者 | 输入 | 实测结果（direct fixture） |
|---|---|---|
| RPH-C `plan_jobs`（L3） | `reaction_graph.v1` | 11 条 obligation：`single_point×5` + `peb_scan×2` + `ts_opt×2` + `frequency×2`；2 条 TS 的 `job_key` 互异 |
| RPH-F | `reaction_graph.v1` + `stoichiometry`/`standard_state` | 用投影后的 `Delta E = ΣνE(products) − ΣνE(reactants)`；未声明时如实报 `standard_state_undeclared` |
| RPH-ML | 观测 + 图身份 | 不在本文范围 |
| ACP | `rph-p export-acp --batch <EXPLAIN run dir>` | `snapshot.json` + `geometries/`；无 HTML/SVG/PNG；`initial_guess` 只进 `geometries`，不进 `key_conformers`；`generated_at`/git revision 使快照**非逐字节确定**（导出物，不属于六工具契约） |

注意：`compute_spec` 为每条路径声明了 `irc`，但 RPH-C 在 L3 计划期**有意不排 IRC**
（`rph_core/v5/planning/obligations.py:764` 过滤 `irc`，端点身份由真实图边定义），
这是“声明”与“计划”的口径差，需在下游文档中写明（见 O10）。

### 3.11 批处理 `rph-p run`

```text
rph-p run dataset.json --mode explain --output <dir> [--rule ID]
```

- `dataset.json`：`{records: [...]}` 或记录列表；逐条 `run_record`，坏记录不中断。
- 目录：`<output>/<record_id>/` 下写全部工件（`inspection.json`、`species_candidates.json`、
  `core_graph.json`、`dissipation.json`、`completed_graph.json`、`reaction_graph.json`、
  `projection_receipt.v1.json`、`validation.json`、`unresolved.jsonl`）。
- `<output>/run_summary.json`：`records/ready/projections/failures/rows[]`。
- 退出码：全部 READY→0；任一条非 READY 或失败→3；输入不可读→2。
- **失败语义不一致（小缺口）**：`ContractError` 会写 `unresolved.jsonl`；
  `OSError/ValueError` 只记 summary 行、不写 unresolved（`cli.py:596–599`），见 O7。

### 3.12 状态机与门控矩阵

| 阶段 | 可能状态 | 下一阶段门 | 不通过时的去向 |
|---|---|---|---|
| S1 inspect | READY / NEEDS_COMPLETION / REVIEW_REQUIRED / UNSUPPORTED / INVALID | **不阻断**：非 READY 记 unresolved 后仍继续 | unresolved（记录诊断） |
| S2 transform | 同上 | **不阻断**：同上 | unresolved |
| S3 identify | READY / REVIEW_REQUIRED / UNSUPPORTED / INVALID | **仅 READY** 继续 | 短路 + unresolved + 投影未解决 |
| S4 dissipation | READY / REVIEW_REQUIRED | 总是继续（REVIEW 会降级 S5） | 诊断进入 S5 |
| S5 compile | READY / REVIEW_REQUIRED / INVALID | 总是进入 S6（审计） | 诊断进入 S6/投影门 |
| S6 validate | READY / INVALID（+`valid`） | **仅 valid** 进入投影门 | unresolved |
| S7 投影 | projected / unresolved | 五条全满足 | 不写兼容图 |

> 注意区分两种语义：**单命令**（`inspect`/`transform`/…）按各自状态返回 0 或 3；
> **批处理** `run` 只把 `READY` 计为成功，`NEEDS_COMPLETION`/`REVIEW_REQUIRED`/`UNSUPPORTED`
> 都计入 `failures` 并以 3 退出（但工件仍写全，供人审）。

---

## 4. 契约、哈希与确定性

### 4.1 身份与哈希

| 对象 | 规则 | 代码 |
|---|---|---|
| `species_id` | `sp_<hash>`，只由 **canonical isomeric SMILES + charge + multiplicity** 决定；`charge/multiplicity=null` 也参与哈希（未解析身份不与中性单重态共享 id） | `models.species_id_for:334` |
| `AtomUID` | `species_id:atom_index`，`atom_index` 是 canonical SMILES 解析顺序（输入 SMILES 顺序不泄漏） | `models.AtomUID`、`molecule.py` 文档 |
| `core_graph_hash` | 化学内容：reaction_type/template/activation_mode + species + steps（含 `charge_changes`）+ pathways + rules；排除 ids/status/diagnostics/coverage/source/mode | `models.core_graph_hash:369` |
| `completed_graph_hash` | 嵌入的 core + 排序后的 species + reactions（含计量/path_ids/evidence_state）+ `model_spec` 的化学子集；validation/provenance 不参与 | `models.completed_graph_hash:450` |
| `projection_receipt` | 不含时间戳、不含 run id；记录 record/mode/input_digest/两个 graph id+hash/validation id/机制审核状态/projector/规则版本 | `api._projection_receipt:434` |
| 规则 `content_hash` | envelope 去掉 path/description/notes 后的 canonical JSON sha256；改化学字段即变，改散文不变 | `rules.rule_content_hash:43` |

### 4.2 PREDICT / EXPLAIN 隔离

- PREDICT 记录白名单校验（`PredictInputLeakage`，稳定错误码 `predict_input_leakage`）；
- PREDICT 工件中 `record.observed` 强制清空（`mode_safe_record`），EXPLAIN 保留；
- PREDICT 的 `input_digest` 只覆盖白名单字段，因此“改答案不改输入”可被独立验证；
- EXPLAIN 若提供 `derivation` 块，其 `research_mode` 必须为 `explain` 且 `source_reaction_id` 必填。

### 4.3 确定性清单

六工具满足：无时钟、无 RNG、无网络、无 subprocess、无环境变量读取（除规则目录覆盖
`RPH_P_RULES_DIR`）、所有列表排序/按 role 固定顺序、validate 不改输入。
`run_record` 的产物在相同输入/规则版本下逐字节一致（Wave-3/5 已验收）。
**例外**：`export-acp` 的 `generated_at` 与 git revision（导出物，不属于六工具）。

### 4.4 已登记的契约缺口（需要在下一次契约修订处理）

| # | 缺口 | 影响 | 建议 |
|---|---|---|---|
| C1 | Wave-0 fixture 引用的 `nitrone_3_2_direct` content_hash 不可复现（规则内容未发布） | 该 fixture 的 `core_graph_hash` 不能作 golden | 用已登记规则重新生成 fixture（O8） |
| C2 | `regio swapped` 对 >2 个 dipolarophile 标签的语义未冻结 | oxyallyl 5 标签依赖“交换成键两个标签”的隐含约定 | 在 schema 文本冻结该语义 |
| C3 | schema 无“清除芳香性”操作 | 呋喃去芳构化靠执行器隐式清标记 | 明确写进规则内容/校验器 |
| C4 | 无 `kind: transform` 的 allenamide→2-oxyallyl 活化规则 | 12 条 [4+3] 记录 `UNSUPPORTED` | 新增规则 + 化学审核（O9） |
| C5 | `molecularity` 只是列表，无 per-molecularity 证据/状态 | 审核结论只能写在 prose/本地 JSON | 在 content 增加 machine-readable status/provenance |
| C6 | 规则 envelope 不含 reviewer/date/evidence | content hash 变化无法绑定批准记录 | envelope 增加可选 review block（不参与哈希或参与需明确） |

另有本次审计新增的两条（非规则 schema，属流程）：

| # | 缺口 | 影响 |
|---|---|---|
| C7 | `compute_spec` 声明 `irc`，C 的 L3 计划不排 IRC | 交接口径不一致，易被误读为“P 漏声明/C 漏执行” |
| C8 | `energy_unit` 在缺 `defaults.yaml` 时静默回落 `hartree` | 安装态可能悄悄用错单位；独立发行必须消除 |

---

## 5. 质量门与今日实测

### 5.1 测试矩阵

10 个文件：contract / center / core_rules / compilation / recovery / validation /
minimal_integration / acp_snapshot / identity / projection_energy。
其中 `acp_snapshot.py`、`test_rph_p_acp_snapshot.py`、`test_rph_p_identity.py`、
`test_rph_p_projection_energy.py` 在当前工作树中**尚未提交**（WIP）。

### 5.2 今日实跑

| 项 | 结果 | 说明 |
|---|---|---|
| `rph_p_minimal_smoke.py` | **8/8 通过，exit 0** | direct PREDICT/EXPLAIN + condensation EXPLAIN 全链 READY；2 路径/1 产物/2 步；耗散 4/4/6 边；投影 2 路径→11 obligations |
| `pytest` 10 个 RPH-P 文件 | **232 passed，50 errors** | 50 个 error 全部是 `tmp_path` 夹具创建/复用被 Windows 沙箱拒绝（`PermissionError [WinError 5]`），**非断言失败**；单文件运行同样在 tmp 目录处中断。该套件在 12-03 的签收记录为 189 passed（7 文件，当时未遇本机 tmp 限制） |
| 交付报告基线 | V5 102 / V4 40 / `check_imports` PASSED | 见 `docs/RPH_P_MINIMAL_V1_DELIVERY.md` §3 |

> 说明：本次会话的沙箱对 workspace 目录设置了 `Everyone:(DENY)(DC)`（禁止删除子项）
> 并对新建 tmp 目录回收权限，导致 pytest 的 `tmp_path` 轮转失败；这是**环境限制**，
> 不是 RPH-P 回归。测试断言层面未见新增失败。

### 5.3 零容忍指标（引自已签收交付报告）

错误映射接受 0；READY 图不守恒 0；未授权骨架改变 0；声明范围内漏枚举 0；
静默失败 0；运行时 Agent 调用 0；重跑逐字节一致。

### 5.4 性能画像（本机，direct EXPLAIN fixture，N=15）

| 工具 | 中位 (ms) | P95 (ms) | 备注 |
|---|---:|---:|---|
| inspect | 30.6 | 32.2 | 含规则加载 |
| transform | 31.2 | 35.6 | 含内部 inspect（若未传） |
| identify | 34.2 | 37.7 | 含规则匹配/重放 |
| dissipation | 29.6 | 33.8 | |
| compile | 40.1 | 52.5 | 含 `defaults.yaml` 解析 |
| validate | 5.6 | 7.1 | 纯审计 |
| **run_record** | **178.4** | **219.1** | 六工具串联 |

按阶段归因（同一批测量）：

| 阶段 | 中位 (ms) | 主要成本 | 对应优化 |
|---|---:|---|---|
| S1 inspect | 30.6 | 5 次 YAML（规则目录全量解析） | O1/O2 |
| S2 transform | 31.2 | 自身 5 次 YAML + 规则匹配 | O1/O2/O5 |
| S3 identify | 34.2 | 5 次 YAML + SMARTS/重放 | O1/O2/O5/O6 |
| S4 dissipation | 29.6 | 5 次 YAML + 触发评估 | O1 |
| S5 compile | 40.1 | 5 次 YAML + `defaults.yaml` + 三份 spec | O1/O3 |
| S6 validate | 5.6 | 独立重放/审计 | O5 |
| S7 投影 | 未单列（含在 run_record） | 图转换 + 哈希 | O4 |

cProfile（10 次 `run_record`，总 4.41 s）：**yaml 解析累计 3.74 s ≈ 85%**；
`load_rule_dir` 40 次、`load_rule_document` 200 次、`safe_load` 210 次（= 21 次/record）；
`config_loader.load_config` 10 次 ≈ 1.06 s（≈ 24%）。
分阶段 YAML 次数实测：inspect 5、transform +5、identify +5、dissipation +5、compile +1。

**根因**：`rules.load_rule_dir(dir, kind=...)` 先 `load_rule_document` 解析**目录下所有**
`*.yaml`，再按 kind 过滤；4 个阶段各加载一次目录 → 4×5=20 次规则解析/record。
四阶段合计只需要 5 个规则文件（每阶段只需其中 1–2 个），其余 15 次解析纯属重复。
`compile` 又额外解析 45 KB 的 `config/defaults.yaml`。

### 5.5 P → C 交接实测

direct fixture 投影后：`rg_fe22380dfbab`，2 pathways / 2 steps；
L3 `plan_jobs` → 11 obligations（5 single_point + 2 peb_scan + 2 ts_opt + 2 frequency），
2 个 TS `job_key` 互异，满足“同产物异进攻路径各自独立”的设计目标。

---

## 6. 优化清单（按 ROI 排序）

> 编号 O1–O11；每项给证据、改法、预期，关键项另给风险与验收。预期均为**估计**，落地后需复测。

### O1 规则与配置缓存（最高 ROI）

- **证据**：85% 时间在 YAML；21 次解析/record；同一进程内 batch 每条记录重复解析。
- **改法**：在 `rules.py` 增加进程内缓存，key = `(规则目录绝对路径, 文件 mtime_ns, size)`；
  `load_rule_dir` 命中缓存直接返回深拷贝或只读映射；提供 `clear_rule_cache()`/
  `RPH_P_RULES_DIR` 变化时自动失效。`config_loader.load_config` 同样按 `(path, mtime)` 缓存，
  或直接在 P 内用常量替代。
- **预期**：单例 178 ms → **40–70 ms**（YAML 占比降到 <10%）；batch 提升更明显。
- **风险**：规则热更新不可见（用 mtime 失效 + 显式 clear 解决）；缓存返回可变对象被下游改写
  （返回深拷贝或冻结）。
- **验收**：同一 fixture 重跑逐字节一致；改一个规则文件的 mtime 后 content_hash 变化；
  benchmark 复测 P50/P95。

### O2 按 kind 预过滤，避免解析无关规则

- **证据**：`load_rule_dir` 先解析后过滤，4 个阶段各解析全部 5 个文件。
- **改法**：文件名→kind 的轻量索引（例如 `core/*.yaml` 命名约定，或先读首行 `kind:`），
  过滤后再完整解析；或让每类规则各用一个子目录。
- **预期**：规则解析次数 20 → 5（与 O1 叠加后接近 0）。
- **风险**：规则文件命名/首行格式变化；需要迁移 5 个文件（可由加载器兼容两种布局）。
- **验收**：解析计数脚本（本次用的方法）从 21 降到 6。

### O3 `energy_unit` 去 repo 依赖

- **证据**：`compile._evaluation_protocol` 读 `config/defaults.yaml`；缺失时静默 `hartree`。
- **改法**：单位常量放包内（或复用 `acp_chem_core.units`），配置只做显式覆盖；
  缺配置时**报诊断**而不是静默。
- **预期**：-20–50 ms/record；消除安装态单位错误风险；独立包的必要条件。
- **验收**：无 `config/` 的干净 venv 中 `energy_unit` 仍正确；fixture 哈希不变。

### O4 减少重复 payload 校验

- **证据**：`validate_payload` 在每个工具入口/出口都跑；`normalize_payload` 91750 次/10 次运行。
- **改法**：明确 trust boundary（CLI/文件入口校验一次，内部函数假定已校验），
  或按 `content_hash` 记忆化校验结果。
- **预期**：-10–20 ms/record；风险低但需要类型/契约测试兜底。
- **验收**：契约负例仍全部被拒（现有 6 类故障注入测试）。

### O5 分子规范化缓存

- **证据**：`parse_smiles` 6 ms/record（profiler），同一 SMILES 在六工具间反复解析。
- **改法**：`functools.lru_cache` 包装 `parse_smiles/canonical_smiles/molecule_formula`，
  注意返回 RDKit Mol 的可变性（返回副本）。
- **预期**：O1 之后占比会上升，预计再 -5–10 ms。
- **验收**：物种 id/hash 不变。

### O6 枚举规模预算

- **证据**：center 记录 `unsupported_sites` 但没有硬预算；legacy mapper 有 `--time-limit`。
- **改法**：为 site×regio×stereo 组合设上限（可配置），超限报 `COVERAGE_TRUNCATED` 并降级
  `REVIEW_REQUIRED`；不静默截断。
- **预期**：防止大分子/多官能团导致分钟级枚举；可预测的尾延迟。
- **验收**：构造一个多 site 分子，确认有界且状态正确。

### O7 `run` 失败语义统一

- **证据**：`ContractError` 写 unresolved；`OSError/ValueError` 只写 summary 行。
- **改法**：统一走 unresolved（带 `code=RECORD_IO_ERROR`），summary 同步。
- **预期**：消除“静默失败”的最后一种形态。
- **验收**：给一个不可读记录，确认 unresolved 出现。

### O8 重新生成 Wave-0 golden fixture

- **证据**：C1（fixture 规则 content_hash 不可复现）。
- **改法**：用已登记规则重跑 `scripts/v5/build_rph_p_minimal_fixtures.py`，更新 golden hash；
  在 fixture 清单标注“由哪条规则/版本生成”。
- **预期**：golden 可复现，审计可追溯。
- **验收**：fixture 测试全绿；hash 与规则 `content_hash` 对得上。

### O9 补 oxyallyl 活化 transform（业务缺口）

- **证据**：12 条 [4+3] 记录 `UNSUPPORTED`，缺 allenamide→2-oxyallyl（含 DMDO 环氧化/开环）。
- **改法**：新增 `kind: transform` 规则 + 化学审核 + 黄金对；核心步已能重构 17/17。
- **预期**：真实数据 READY 从 11/31 提升（[4+3] 12 条进入分母）。
- **验收**：新规则 content_hash 进图；至少 12 条从 UNSUPPORTED → READY/REVIEW。

### O10 IRC 口径对齐

- **证据**：`compute_spec` 声明 `irc`；C 的 L3 `obligations` 过滤 `irc`。
- **改法**：二选一——P 不声明 IRC（由 C 在 TS 成功后派生），或 C 计划期显式排 IRC
  并在文档说明。推荐前者（P 的职责是“声明核心 PES 需要什么”，不是“排程”）。
- **验收**：P/C 文档与 `job_type_counts` 一致。

### O11 `export-acp` 可复现性选项

- **证据**：`generated_at` + git revision 使快照不可逐字节复现。
- **改法**：增加 `--deterministic`（省略时间戳/固定 revision）或把 volatile 字段移到
  `provenance` 单独文件。
- **验收**：两次导出逐字节一致（deterministic 模式）。

**优先级建议**：O1+O2+O3 一起做（半天到一天），O7 顺手，O4/O5 次之，O6 在真实数据批上评估，
O8/O9/O10 属于契约/科学工作，按发布节奏排。

---

## 7. 若要独立发行：最小改造路线

> 目标：`pip install rphp` 后，在**源码树不可见**的干净 venv 中运行六工具，
> 只装声明依赖，规则随包，C-3 写保护可用。**不拆仓库、不复制契约**。

### 7.1 七项清单

| # | 工作 | 内容 | 估算 |
|---|---|---|---:|
| P1 | CLI 懒加载 | `cli.py` 顶层 import `mechanism.api` 会把 legacy（mapping/compile/templates/atom_mapping）全部拉进来；改为按子命令 lazy import，minimal 路径不再加载 legacy | 0.5 d |
| P2 | 契约上移 | 把 24 个符号中的共享部分（`reaction_graph.v1`、roles、canonical hash/ID/write helpers）移入 `acp-contracts`（T04-A），`rph_core.v5.contracts` 变薄转发；P 只依赖内核 | 1.5–2 d |
| P3 | 新顶层包 `rphp` | 把 `minimal/` + minimal CLI + P 专用 schema 移入 `rphp`；`rph_core.v5.mechanism` 保留薄转发（兼容窗口），消费者逐个切换 | 2 d |
| P4 | runtime 归属 | `write_guard`/`service_lock` 迁入共享 runtime 内核（或 P 包内的 stdlib-only 实现 + RPH 侧转发）；`energy_unit` 去 `defaults.yaml` | 0.5–1 d |
| P5 | 包数据 | 规则 YAML 已在 wheel；legacy 模板要么打进包数据，要么在独立发行中明确“legacy 不在范围”；补 `py.typed`/README | 0.5 d |
| P6 | 发行元数据 | `packages/rphp/pyproject.toml`：name/version 0.1.0、`dependencies=[rdkit, pyyaml]`、console script `rphp`（或 `rph-p`）、`package-dir` 映射、`[tool.setuptools.package-data]` | 0.5 d |
| P7 | 验收资产 | 独立 golden fixtures（6 个 JSON + audit）、6 命令 wheel smoke、C-3 正反例、确定性复跑、CI job | 1 d |

合计约 **6–8 人日**；P2/P3 可合并设计，实际可压到 3–4 天。

> **探针与发行的区别**：P1–P2 完成后可以先做一个**只用于验证的 wheel**（仍打包
> `rph_core` 子集，只装在隔离 venv、不与主发行共装），用来提前暴露包数据/路径/
> 默认配置问题；它不能作为对外发行物，因为会与主发行争用 `rph_core` 路径。
> 真正的对外发行必须等 P3（新顶层包）完成。

### 7.2 退出标准（对齐 Runbook G05/G06/G09）

1. `rphp` wheel 在干净 venv 安装，`rphp.__file__` 位于 site-packages；
2. `inspect/transform/identify/dissipation/compile/validate/run` 七个命令业务样例全 0；
3. 无 `rph_core`/`rph_service` 可 import 时仍能拒绝受保护数据根（退出码 2 + `forbidden_writer`）；
4. 相同输入两次运行产物逐字节一致；
5. 规则 `content_hash` 与图内引用一致；
6. 依赖图检查：`rphp` 不 import `rph_*`，`rph_*` 只通过薄转发 import `rphp`；
7. 旧命令（`rph-p`）在完整安装下行为不变。

### 7.3 明确不要做的事

- ❌ 复制 `rph_core/v5/contracts.py` 进 P 包（第二份真相，契约漂移）；
- ❌ 让两个 distribution 同时打包 `rph_core` 路径（安装/卸载互相破坏）；
- ❌ 在 T01 完成前搬目录/拆仓库（Runbook 第 13 节）；
- ❌ 把 `write_guard` 复制成两份实现（C-3 会分叉）；
- ❌ 为了“独立”把 legacy `map/compile` 强行塞进 minimal 包（两代语义不同）。

### 7.4 风险

| 风险 | 说明 | 缓解 |
|---|---|---|
| 版本偏斜 | `rphp` 的 `reaction_graph.v1` 与 RPH-C 期望不一致 | 契约上移后由 `acp-contracts` 版本锁定；P/C 各自声明兼容区间 |
| 双包共存 | 用户同时装 `reaction-profile-hunter` 与 `rphp`，转发层重复 | 兼容窗口内 `rph_core.v5.mechanism` 只转发到 `rphp`，检测双实现并告警 |
| 规则治理 | 规则 YAML 在两处维护 | 单一源在 `rphp`，RPH 仓通过依赖引用，不在 RPH 侧保留第二份 |
| ACP 依赖 | ACP 消费 snapshot 但未版本化 | 先把 snapshot schema 纳入 P 的发布契约与 golden |

---

## 8. 待确认问题（决定下一步走向）

1. **目标消费者是谁？** 只有 RPH-C/ACP（同仓）→ 做到 L1 即可；要给外部/独立发布 → 才做 L2。
2. **legacy `map/compile` 是否随独立包发行？** 若是，必须打包 `mechanism_templates.yaml`；
   若否，独立包只承诺 minimal 六工具，legacy 留在主发行。
3. **是否接受 import 路径迁移到 `rphp.*`？** 这决定 P3 的兼容窗口长度与下游改动量。
4. **规则包谁维护、版本节奏如何？** 规则 `content_hash` 是图哈希的一部分，规则升级会使
   旧图不可复现；需要“规则版本 × 包版本”矩阵。
5. **IRC 口径**：P 声明还是 C 派生（O10），需要下游 owner 拍板。

---

## 附录 A：关键代码位置

| 主题 | 位置 |
|---|---|
| CLI 子命令与退出码 | `rph_core/v5/mechanism/cli.py:48`（parser）、`:571`（batch）、`:647`（export-acp）、`:689`（C-3 guard） |
| 六工具冻结签名 | `rph_core/v5/mechanism/minimal/api.py:65–158` |
| 批处理与短路 | `minimal/api.py:236` |
| 投影门 | `minimal/api.py:378`、`:468` |
| 记录校验/白名单 | `minimal/models.py:1473`、`:1564` |
| 状态枚举 | `minimal/models.py:93` |
| 哈希 | `minimal/models.py:369`、`:450` |
| 耗散分类 | `minimal/models.py:209` |
| 规则加载 | `minimal/rules.py:111`、`:158` |
| inspect 状态 | `minimal/inspect.py:1289` |
| transform 状态 | `minimal/transform.py:376`、`:865`、`:1195` |
| center 状态 | `minimal/center.py:770` |
| dissipation 状态/掩码 | `minimal/dissipation.py:985–1019` |
| compile 状态/规格 | `minimal/compile.py:533`、`:698`、`:876` |
| validate 汇总 | `minimal/validate.py:2185` |
| 投影实现 | `minimal/compat.py:416` |
| ACP 快照 | `minimal/acp_snapshot.py:38`、`:1072` |
| 写保护 | `rph_core/utils/write_guard.py:52`、`:117` |
| 包数据 | `pyproject.toml:180–185` |
| C 侧 IRC 过滤 | `rph_core/v5/planning/obligations.py:764` |

## 附录 B：复现命令

```powershell
$py = '.\.venv\Scripts\python.exe'
# 1) 端到端 smoke（8/8）
& $py scripts/v5/rph_p_minimal_smoke.py --out <writable-dir>

# 2) RPH-P 测试（本机沙箱下 tmp_path 受限，见 §5.2）
& $py -m pytest -q -p no:cacheprovider --basetemp <writable-dir> `
    tests/test_rph_p_contract.py tests/test_rph_p_center.py tests/test_rph_p_core_rules.py `
    tests/test_rph_p_compilation.py tests/test_rph_p_recovery.py tests/test_rph_p_validation.py `
    tests/test_rph_p_minimal_integration.py tests/test_rph_p_acp_snapshot.py `
    tests/test_rph_p_identity.py tests/test_rph_p_projection_energy.py

# 3) 单条记录全链
& $py bin/rph-p run <dataset.json> --mode explain --output <run-dir>

# 4) 投影 + C 计划
& $py bin/rph-c plan --graph <run-dir>/<record>/reaction_graph.json --level L3 --out <plan-dir>

# 5) ACP 快照（需 EXPLAIN batch）
& $py bin/rph-p export-acp --batch <run-dir> --out <snapshot-dir>

# 6) 性能画像（本次使用的脚本在仓外 _scratch/rphp-audit/）
& $py <scratch>/profile_tools.py
& $py -X importtime -c "import rph_core.v5.mechanism.cli"
```

## 附录 C：今日实测原始数字

| 指标 | 值 |
|---|---|
| smoke | 8/8 passed，exit 0 |
| direct EXPLAIN | status READY；2 paths / 1 product / 2 steps；dissipation 4 edges；valid=True |
| condensation EXPLAIN | status READY；2 paths；dissipation 6 edges；valid=True |
| 投影 | `rg_fe22380dfbab`；2 pathways / 2 steps；11 obligations（5 single_point + 2 peb + 2 ts_opt + 2 frequency）；2 distinct TS keys |
| pytest | 232 passed / 50 errors（全部 tmp_path 环境错误） |
| 单例耗时 | median 178.4 ms；P95 219.1 ms（N=15） |
| YAML 解析 | 21 次/record；占 cProfile 累计 85% |
| CLI import | 234 ms cumulative / 275 ms wall |
| wheel 4.0.1 | 288 个条目；含 5 个规则 YAML；不含 `config/` |
| mechanism 源码 | 17,063 非空行（minimal 12,692 + cli 624 + legacy 3,747） |
| 规则 | 5 个 YAML / 734 非空行；`RULE_SET_VERSION=rph-p-minimal-rules-1.0.0` |

---

### 附：本文没有验证的事

- ACP 侧是否已按 `rphp.acp-snapshot.v1` 实际消费（只验证了 RPH 侧导出器与契约测试）；
- `packages/rphp` 的构建/安装矩阵（尚未创建）；
- Windows 之外的 CI 行为、PyPI 发布元数据检查；
- 真实数据 31 条的全量重跑（本次只跑了 fixture smoke；真实数据结果引自 12-03 交付报告）。
