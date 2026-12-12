# ACP V3：三个 Tier-0 内核与 ComputePort 实施记录（2026-12-10）

状态：**已实施（本地工作树，未提交、未推送）**
范围：Reviewed Runbook 的 T04（三个 Tier-0 内核 `acp_contracts` / `acp_chem_core` / `acp_qc_io`）、
T06（ComputePort 六命令）、9.4（CLI 独立闭环的旧契约回归）以及 T02-B 台账中已合并的小型克隆。
不在范围：T01（保全 / fetch / 语义合并）、T03（legacy writer 运行时熔断）、T02-A（元仓库与 fresh clone）、
T05（ACV 前端）、T07（硝酮真实科研纵切）以及任何真实 QC。
前置记录：同日更早的 P0（CLI / Service 依赖倒置与安装档位）见 `CLI_SERVICE_INDEPENDENCE_2026-12-10.md`。

本记录由文档同步代理（docs-sync）按 2026-12-10 的工作树、源码与各代理报告整理。标注「时点」的数字会随
lead 的集成继续变化；消费者迁移之后的行数等最终数字以
`_scratch\refactor_20261210b\reports\FINAL_REPORT.md` 为准，本文不猜测。

## 1. 结论

1. **三个 Tier-0 内核以导入包形式落在仓库根目录**（与 `rph_core`、`rph_e`、`rph_features`、`rph_ml`、
   `rph_service` 并列）。`packages/acp-*` 是它们各自可独立构建的分发项目，`contracts/` 是跨语言
   schema 源；根发行版 `reaction-profile-hunter` 从这同一份源码打包三个内核。独立内核 **sdist 不是
   受支持的产物**（只验证了 wheel）。
2. **内核是既有纯函数的搬移**：不引入新化学，既有 ID / 摘要 / 规范形式不重新哈希。分层方向固定：
   领域包可以导入内核，内核绝不导入 `rph_*`；由 `tests/test_kernel_layering.py` 用 `ast` 强制。
3. **ComputePort 首版落在 RPH Service 控制面**：`rph_service/compute_port.py`（协议）、
   `rph_service/compute_cli.py`（命令行）、HTTP `POST /api/rph/v1/compute` 与
   `GET /api/rph/v1/compute/capabilities`。六命令 capabilities / status / collect / submit / resume / cancel。
4. **ComputePort 只做离线回放与 dry run**：`real` 被拒绝（退出类别 2），没有通往真实 QC 的许可路径；
   每次状态变更都经 `rph_service.application.execute_command`；一个静态提供方（`rph-c`），无回退；
   按 `request_id` 幂等。它不是四个既有计算入口的包装：不调用 `acp run`、不以子进程调用 `rph-c`、
   不接 PES2TS / CCCP，也不铸造 launch permit。
5. **退出类别 0–5 是 ComputePort 自己的契约**：0 = 命令已被处理（不等于科学通过），1 程序错误，
   2 契约 / 参数错误，3 科学校验失败且禁止自动重试，4 暂时性外部故障（同一 `request_id` 可重试），
   5 退役写入者的写操作被禁止。`WriteForbidden` 在这里映射为 **5**，在领域 CLI
   （rph-p / rph-c / rph-f / rph-t / rph-flow）仍为 **2**。
6. `rph-compute` 是第六个 console script，依赖由 `[service]` 档位提供；它**不在**冻结的旧 CLI 契约内
   （晚于冻结出现，登记在 `tests/test_cli_contract_regression.py` 的 `NOT_FROZEN_ENTRIES`）。
7. **体量口径**：冻结基线是五个 RPH 包 100,885 行产品源码（NBC：非空、非注释行；247 个 Python 文件；
   `_scratch\refactor_20261210b\ledger\baseline-metrics.json`），**不含**三个内核。内核落地与消费者迁移
   之后的行数尚未复算，见 FINAL_REPORT.md。

## 2. 三个内核（runbook T04）

### 2.1 位置与职责

| 内核 | 导入包（仓库根目录） | 分发项目 | 职责 |
|---|---|---|---|
| `acp-contracts` | `acp_contracts/` | `packages/acp-contracts/` | 契约：具名规范化 `acp.canonical-json.v1+sha256`；数据驱动的遗留 ID / 状态 crosswalk；生成的 Pydantic 模型；逐字复现三种 LEGACY 算法（JCS / V5 canonical / service sorted JSON）的具名包装。既有 ID 与摘要绝不重新哈希。唯一第三方依赖 `pydantic`。 |
| `acp-chem-core` | `acp_chem_core/` | `packages/acp-chem-core/` | 化学与几何：CODATA 2018 单位（每个不一致的遗留常量保留自己的名字）；三维几何与 Kabsch（`allow_reflection=False` 为默认，含镜像负例）；六级身份（molecule / species / conformer / reaction / computation / asset），`charge=None` / `multiplicity=None` 保持为 `None`；AtomUID <-> 源位置 <-> XYZ 的可逆映射；纯原子映射处理。基础依赖只有 `numpy`；RDKit 只在 `acp_chem_core.topology`（extra `topology`）。 |
| `acp-qc-io` | `acp_qc_io/` | `packages/acp-qc-io/` | 只读 QC **文本**解析，第一波仅 ORCA 输出。每个解析器返回 `ParseResult[T]`：`parse_state`（complete / partial / failed）、`source_sha256`（所解析字节的 SHA-256）、稳定诊断码、终止证据。截断或缺失的段落绝不伪造 `0.0` / `None` 成功；热化学必须显式给出 `ThermoProtocol`（无模块级默认）；只取文件中最后一个 job 为最终结果；解析器从不给出科学裁决。唯一第三方依赖 `numpy`。 |

模块与函数名以 `packages/<name>/README.md` 为准（例如 `acp_qc_io.final_single_point_energy`、
`acp_qc_io.parse_hessian`、`acp_chem_core.geometry.kabsch`、`acp_contracts.canonical.digest`）。
规范源在 `contracts/`：JSON Schema（draft 2020-12）、黄金向量、
`crosswalk/legacy-status-crosswalk.v1.json` 与 `PROTOCOL.md`。

### 2.2 纯净度与分层规则（runbook 8.4）

- 内核不导入任何 `rph_*` 包；不使用 `subprocess`、`sqlite3`、`argparse` / `click`、环境变量、`print`、
  网络、日志或相对父目录（`../../`）路径；`rdkit` 只允许出现在 `acp_chem_core.topology`。
- 强制方式：根门禁 `tests/test_kernel_layering.py` 检查 `rph_*` 方向、内核间边、`subprocess` / `sqlite3` /
  `argparse` / `click` / `os.environ` / `print()` 与 RDKit 的位置；日志、网络与文件 IO 由各内核自己的
  纯净度测试（`packages/<name>/tests`）检查。
- 允许的内核间依赖只有两条：`acp_chem_core -> acp_contracts` 与 `acp_qc_io -> acp_contracts` /
  `acp_chem_core`，且只有真的导入了公开符号时才算一条边，并必须声明在该内核自己的 `pyproject.toml` 中。
  `acp_contracts` 不导入另外两个内核。
- **时点说明（2026-12-10 20:58 读码）**：三个内核之间当时**没有**互相导入；`acp_chem_core` 为此保留了
  一份 `rph_core.v5.contracts` 规范化哈希的私有逐字副本（`_canonical.py`），三个内核的 `pyproject.toml`
  也只声明 `numpy` / `pydantic`。两条允许的边是门禁的上限，不是已使用的依赖。
- 内核模块还必须符合触达它的入口的安装档位（例如 `acp_contracts` 的 Pydantic 模型不在基础档位内）：
  `tests/test_packaging_manifest.py` 按真实 import 图检查。
- `None` 即未知：任何默认值（`0`、`1`、`0.0`）都不得顶替缺失值。
- 内核自己的测试在 `packages/<name>/tests`，单独运行；根目录套件只收集分层门禁。

### 2.3 布局决定的理由：纯 checkout 免安装

本仓库承诺「纯 checkout、不安装也能用」：`bin/*` 封装与 `tests/conftest.py` 只把**仓库根目录**放进
`sys.path`。若内核放在 `packages/<name>/acp_x/`，消费者不加额外路径就无法导入，消费者迁移也就无从做起。
因此导入包放在根目录，`packages/<name>/` 只留分发元数据（`package-dir = {"" = "../.."}`）、README 与测试。
代价：独立内核 sdist 无法用常规方式把 `../..` 下的包打进 tarball，所以只验证 wheel。

### 2.4 验收状态（时点）

| 检查 | 结果 |
|---|---|
| `python -m pytest -q packages/acp-chem-core/tests` | PASS — `305 passed in 1.22s`（20:42，RPH venv） |
| `python -m pytest -q packages/acp-qc-io/tests` | PASS — `543 passed in 1.73s`（20:42） |
| `python -m pytest -q tests/test_kernel_layering.py` | PASS — `6 passed in 0.38s`（20:42） |
| `python -m pytest -q packages/acp-contracts/tests` | 时点 **FAIL** — 20:42 为 `8 errors during collection`，21:03 复跑为 `6 errors during collection`：活动树的 `acp_contracts/` 当时还缺 `models.py`（20:58 起 `legacy/_jcs.py`、`_v5.py`、`_service.py` 与 21:01 的 `contracts/vectors/canonical.v1.json` 已陆续到位，contracts 代理仍在向仓库转移文件）。`acp_contracts` 的最终状态以 `reports\contracts.md` 与 FINAL_REPORT.md 为准，本文不作 PASS 结论 |
| wheel（从字节一致快照构建，一次性 venv 验证） | 三个内核的 README 均声明已验证；本记录只核对了 `packages/*/README.md` 与 chem-core.md、qc-io.md 的原始输出，未重跑（contracts 部分 NOT_VERIFIED） |
| 独立内核 sdist | NOT_VERIFIED（导入包在项目目录之外） |
| 真实 ORCA 输出上的解析器验证 | NOT_VERIFIED（仓库内没有真实 ORCA 文件，夹具全部是合成的） |

## 3. ComputePort（runbook T06 / 9.2）

### 3.1 落点

| 文件 | 行数（时点） | 作用 |
|---|---|---|
| `rph_service/compute_port.py` | 2,365 | 协议：能力登记表、静态路由、请求身份 / 幂等、六命令、信封、退出类别 0–5、HTTP 状态映射；唯一入口 `handle()`（命令行与 HTTP 路由调用同一个函数）。无 FastAPI、无 `subprocess`、无 `os.environ`、无线程、不导入 QC 启动器。 |
| `rph_service/compute_cli.py` | 558 | `rph-compute` 的 argv 适配：`main(argv=None) -> int`；六个子命令（显式参数或 `--payload FILE`）、`--json`、`--data-root`、`--config`、`--token`、`--request-id`、`--run-id`、`--timeout`。 |
| `rph_service/api.py` | 776 -> 857（纯新增） | `_compute_handle` 与 `_register_compute_routes`，追加在模块末尾；既有路由、导入与行为未变。 |
| `bin/rph-compute` | 23 | 与 `bin/rph-serve` 同形的薄封装（仓库根目录入 `sys.path`，调用 `rph_service.compute_cli.main`）。 |
| `pyproject.toml` `[project.scripts]` | - | `rph-compute = "rph_service.compute_cli:main"`；`tests/test_packaging_manifest.py` 把 `rph_service.compute_cli` 声明为 `service` 档位。 |
| `tests/test_rph_service_compute_port.py` + `_negative.py` | 1,043 + 1,226 | 79 项（compute-port.md）：冻结表、登记表、静态路由、经 `execute_command` 的 submit、重放 / 冲突、离线回放、协作式取消、命令行单行 JSON、HTTP 面；负向文件覆盖退出类别 1–5。 |

### 3.2 六命令

| 命令 | 写状态 | 数据根 | 对应的服务命令 | 说明 |
|---|---|---|---|---|
| `capabilities` | 否 | 不需要 | — | 能力登记表、静态路由、退出码表；纯声明，无副作用 |
| `status` | 否 | 需要（只读，不加锁） | — | 运行状态、取消状态、命令与资产索引、RPH-C 证据 / 完整性 / recheck 裁决；`validation_state` 是数据，永不退出 3 |
| `collect` | 否 | 需要（只读） | — | 产物引用（相对路径 + 产物 ID + sha256），从不返回文件内容；裁决失败时退出 3，但引用仍在 `data` 中 |
| `submit` | 是 | 需要（持实例锁） | `qc.run`（`dry_run`）/ `qc.resume`（`offline-replay`） | 离线回放既有运行目录，或跑一次 RPH-C dry run；`--request-id` 必填（幂等身份） |
| `resume` | 是 | 需要（持实例锁） | `qc.resume` | 续跑既有运行，已完成的 attempt 复用；目标运行裁决失败时在任何派发之前以 3 拒绝 |
| `cancel` | 是 | 需要（持实例锁） | `qc.cancel` | 协作式取消请求；`cancel_requested` 不等于 `cancelled`，从不声称杀掉了进程 |

能力 ID 的形式是 `qc.<job_type>@<level>`（例如 `qc.geometry_opt@L2`）。静态全集是 V5 的 4 个 level × 8 种
job type = 32 个 ID，静态路由表把全部 `(capability_id, "1.0")` 指向唯一提供方 `rph-c`；当前配置下登记表
声明 16 个能力（由各 level 的 `required_job_types` 导出）。未知 ID -> `unknown_capability`，未知协议版本 ->
`unsupported_protocol_version`（均为类别 2），没有回退。

### 3.3 信封

`--json` 在 stdout 上只打印**一行** JSON，恰有七个顶层键；日志、诊断与 traceback 只走 stderr。

```
schema_version : "rph.compute.envelope.v1"
command        : capabilities | status | collect | submit | resume | cancel
ok             : bool        （true <=> exit_code == 0 <=> error 为 null）
exit_code      : 0 | 1 | 2 | 3 | 4 | 5
error          : null | {code, message, retryable, details}     （retryable <=> exit_code == 4）
request_id     : str | null
data           : object | null   （出错时如有部分结果同样给出，例如类别 3 时的产物引用）
```

请求文档：`{"command": ..., "request_id": ..., "payload": {...}, "wait_seconds": ...}`；未知键即
`invalid_request`（严格 schema）。`request_id` / `run_id` 必须匹配 `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`。
`data` 内的 `schema_version` 分别为 `rph.compute.capabilities.v1` / `.status.v1` / `.collection.v1` /
`.submission.v1` / `.cancellation.v1`。

错误码是封闭的 v1 词表：类别 1 `internal_error`；类别 2 `invalid_request`、`unknown_command`、
`unknown_capability`、`unsupported_protocol_version`、`request_conflict`、`not_found`、
`execution_mode_refused`、`unauthenticated`、`forbidden_actor`；类别 3 `validation_failed`；
类别 4 `service_unavailable`（`details.reason` 为 data_root_busy / run_busy / revision_race /
admission_refused:<limit> / database_locked 之一）；类别 5 `write_forbidden`。

幂等建立在既有操作日志上，没有第二个请求存储：`idempotency_key = "compute:<request_id>:<command>:<attempt>"`，
载荷摘要是 `sha256-canonical-json-v1`。同一 `(request_id, command)` + 同一载荷 -> 重放已记录的结果
（`replayed: true`，不重新执行）；同一 `(request_id, command)` + 不同载荷 -> `request_conflict`（类别 2，
HTTP 409），什么都不记录。唯一不重放的已记录结果是**暂时性**失败（类别 4）：同一 `request_id` 以
`attempt + 1` 重新尝试。

### 3.4 退出码表

| 退出码 | 含义 |
|---|---|
| 0 | 命令已被处理；计算与科学结果在 `data` 中（退出 0 从不表示计算或科学通过） |
| 1 | 程序错误：未预期的异常；保留日志，不要自动重试（`error_id` 在 stdout，traceback 只在 stderr） |
| 2 | 契约或参数错误：修正请求（JSON 无效、未知命令或能力、schema 违例、请求冲突、被拒绝的执行模式、未知运行） |
| 3 | 科学校验失败，且禁止自动重试（RPH-C 的证据 / 完整性 / recheck 裁决） |
| 4 | 暂时性外部故障：用同一 `request_id` 重试可能成功（数据根被占用、数据库被锁、准入被拒、修订竞争） |
| 5 | 退役写入者的写操作被禁止（`rph_core.utils.write_guard.WriteForbidden`）；领域 CLI 保持历史的退出码 2 |

### 3.5 HTTP 映射

| 路由 | 说明 |
|---|---|
| `POST /api/rph/v1/compute` | 请求体即命令文档；写命令最多等待 `wait_seconds`（默认 30，上限 300），超时返回 200 且 `pending: true` 并附 `poll` 提示，服务端继续跑该作业 |
| `GET /api/rph/v1/compute/capabilities` | 等价于 `capabilities`；与服务上其它非 health 路由一样需要凭据 |

| 退出类别 | HTTP 状态 |
|---|---|
| 0 | 200（`pending: true` 的写命令也是 200，轮询 `status`） |
| 1 | 500 |
| 2 | 400；`request_conflict` 409、`unauthenticated` 401、`forbidden_actor` 403、`not_found` 404 |
| 3 | 422 |
| 4 | 503 |
| 5 | 410 |

两条路由自己解析请求体并在端口内解析凭据，所以畸形请求体、缺失凭据（401）或未知命令都以 ComputePort
信封报告，而不是通用的请求校验信封。

### 3.6 未接线项与边界

- **`real` 被拒绝。** 登记表把 `real` 列在 `execution_modes.refused` 下；带 `real` 的 `submit` 得到
  `execution_mode_refused`（类别 2），无论 `compute_enabled` 是真是假——ComputePort v1 没有任何许可路径
  能让 QC 程序运行。真实派发仍留在 `rph-serve`、`compute_enabled` 与 launch-permit 闸门之后。
- **PES2TS 离线回放未做。** Runbook 9.2 要求的 PathBundle -> SeedProposal -> ValidationResult 离线回放
  依赖 B07（PES2TS 仓库 21 tracked + 9 untracked + 1 个未审阅的 stash，须先形成干净 commit 才能作为
  离线夹具基线，且该仓库在本工作区之外），本轮没有接入。
- **进程内命令行是短寿命的单写入者。** `submit` / `resume` / `cancel` 必须持有数据根的实例锁（规则 C1）；
  `rph-serve` 持有数据根期间它们回答退出码 4，调用方改用 HTTP。`status` / `collect` 不加锁打开服务状态，
  可与运行中的服务并存；`capabilities` 完全不需要数据根。
- **`--data-root` 缺省值**与 `rph-serve` 相同（仓库服务配置 / `<repo>.parent/research-data/rph`）；
  测试与冒烟一律显式传入，省略它的调用者指向的是生产数据根。
- **校验裁决只看结构与完整性。** `passed` 表示 RPH-C 的证据与完整性报告没有错误（dry-run 资产按设计是
  `not_real`），它不是科学准入；`status` 永不因它退出 3。recheck 是可选项（`recheck: true`）。
- **等待模型。** 进程内写命令默认等待 600 秒（`--timeout`，`cancel` 为 60 秒）；预算用尽时命令行发起一次
  真正的协作式取消（`<request_id>.timeout`），因为进程内调用不能把作业留在身后继续运行。

## 4. 克隆合并（T02-B 台账项）

### 4.1 已合并的小型克隆（2026-12-10 读码核对）

| 台账号 | 合并 | 现状 |
|---|---|---|
| UTL-05 | `_sequence` 5 -> 1 | 唯一定义在 `rph_core/v5/planning/assets.py`；`integrity.py`、`obligations.py`、`recheck.py`、`runner.py` 改为 `from rph_core.v5.planning.assets import _sequence` |
| HSH-03 | JCS 单模块路径 | `rph_ml/admission.py` 改为 `from rph_e import contracts as jcs`，不再直接导入 `rph_e.contracts.v2.jcs`，全仓只剩一个 JCS 模块对象与一个 `ContractError` 类；摘要不变 |
| UTL-07 | `_structure_smiles` 2 -> 1 | 唯一定义在 `rph_e/literature_graph.py`；`rph_e/mapping/rph_p_record.py` 改为从那里导入 |
| HSH-02 | `rph_service/projections.py` 的 sha256 助手**保留** | `_sha256_bytes` / `_sha256_file` 与 `rph_core.v5.contracts` 计算同样的 SHA-256，但投影模块禁止导入 `rph_core`（`tests/test_rph_service_projections.py` 断言），因此不借用；台账裁定为 keep |
| HSH-01 | 五种规范化 JSON 算法**保持不动** | 同一载荷给出五种不同摘要是既有持久化身份，统一即重新哈希；`acp_contracts.legacy` 的作用是逐字复现它们，不是合并它们 |

### 4.2 消费者迁移（lead 执行，时点 2026-12-10 20:58）

`rph_core` 中已有以下模块改为从 `acp_chem_core` 薄重导出（方向：领域包 -> 内核）：
`utils/constants.py`（-> `acp_chem_core.units`）、`utils/bond_pairs.py`（-> `acp_chem_core.mapping`）、
`utils/geometry_tools.py`（distance / rmsd / kabsch_rmsd）、`utils/molecular_graph.py`（bond_graph /
connected_components）、`utils/reaction_identity.py`、`utils/artifact_reconciler.py`
（-> `acp_chem_core.topology.species`）、`v5/planning/integrity.py`、`v5/planning/assets.py`、
`v5/planning/geometry.py`（-> `acp_chem_core.topology.embedding`）。当时没有任何 `rph_*` 模块导入
`acp_qc_io` 或 `acp_contracts`。迁移仍在进行，等价性证明、全套测试结果与迁移后的行数见 FINAL_REPORT.md。

## 5. 验收证据位置

仓外证据目录：`E:\Calculations\AI4S_ML_Studys\Phobol\_scratch\refactor_20261210b\`

| 证据 | 位置 |
|---|---|
| 契约内核报告（acp-contracts） | `reports\contracts.md` |
| 化学内核报告（acp-chem-core） | `reports\chem-core.md`（内核套件 `305 passed`、numpy-only 与 numpy + rdkit 两个 venv 的 wheel 证明、镜像负例） |
| QC 文本解析内核报告（acp-qc-io） | `reports\qc-io.md`（`543 passed`、与既有解析器的逐位等价 177 项、17 组有意保留的语义差异 D1–D17、wheel 证明） |
| ComputePort 报告 | `reports\compute-port.md`（信封字段、退出码表、命令 × 退出类别矩阵、HTTP 映射、幂等模型、未接线项） |
| CLI 独立闭环报告（9.4） | `reports\cli-closure.md`（102 用例 × 8 入口的 A/B 冻结、黄金文件 sha256 `07e9f1fe…b9003`、wheel 契约回放） |
| 基线计量与冗余台账（T02-B） | `reports\ledger.md`、`ledger\baseline-metrics.json`、`ledger\REDUNDANCY_LEDGER.md` |
| 工作区组件图与 Runbook 存档 | `reports\docs-map.md`、`Phobol\docs\architecture\` |
| 冻结前像 | `preimage\`（554 个文件 + `SHA256SUMS.txt`、`GIT_HEAD.txt`、`GIT_STATUS.txt`，只读） |
| 汇总 | `reports\FINAL_REPORT.md`（lead；最终行数、全套测试、删除清单以其为准） |

本文写成时（2026-12-10 21:00 前后）`reports\` 下已落盘的是 chem-core.md、qc-io.md、compute-port.md、
cli-closure.md、ledger.md、docs-map.md 与 LEAD_NOTES.md；其余以实际落盘为准。

## 6. 残留与后续

- **stub 目录（待仓库所有者删除）。** 三个内核最初建在 `packages/<name>/acp_x/`，布局决定之后在根目录
  重建，旧位置留下一行式惰性 stub（会话内无法在 `RPH\` 下删除）。时点 20:58：`packages\acp-chem-core\acp_chem_core\`
  与 `packages\acp-qc-io\acp_qc_io\` 已不存在；`packages\acp-contracts\acp_contracts\`（5 个 stub）仍在。
  内核目录下的 `__pycache__` 同样可删。
- **acp_contracts 的活动树在本文写成时仍在转移**（见 2.4）；其分层门禁虽已通过（门禁只导入各内核的顶层包），
  但 `packages/acp-contracts/tests` 的结果需在文件齐备后重跑。
- **独立内核 sdist 未验证**；根发行版捆绑三个内核已有 `tests/test_kernel_layering.py` 的静态断言，
  wheel 级验收见 FINAL_REPORT.md。
- **PES2TS 离线回放被 B07 阻塞**（未做，见 3.6）。
- **未做的 Runbook 项**：T01（保全 / fetch / 语义合并，需要 ADR 签核且会写 8 个 worktree 共用的对象库）、
  T03（legacy writer 熔断，涉及其它仓库与真实部署）、T02-A（元仓库、`git init`、fresh clone）、
  T05（ACV 前端）、T07（真实科研纵切与真实 QC）。
- **CI 未变。** `.github\workflows\ci.yml` 与冻结前像逐字节一致；分层门禁、ComputePort 与契约回归套件
  都不在 CI 门槛内，只在本地全量套件中运行。
- **`rph-compute` 未冻结进旧 CLI 契约**：它晚于冻结出现；要冻结，需把它加入 `ENTRIES` 并补
  `help` / `capabilities` 两个用例后重放、追加到黄金文件（步骤见 cli-closure.md §7）。
- **平台范围**：契约冻结与回放只在 Windows / CPython 3.12.7 上做过；Linux / 3.11 为 NOT_VERIFIED。
- **体量**：消费者迁移后的行数、净减少量与旧实现残余尚未复算，见 FINAL_REPORT.md。
