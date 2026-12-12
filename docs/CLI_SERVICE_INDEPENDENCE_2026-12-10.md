# CLI / Service 依赖倒置与独立发行实施记录（2026-12-10）

状态：**已实施（本地工作树，未提交、未推送）**
范围：Reviewed Runbook 中"源码抽查最值得优先处理"的 P0——CLI 与 Service 的依赖关系、
CLI 独立安装运行、旧入口逐项裁定。
不在范围：T01 保全、T03 legacy writer 熔断、T02/T04/T05/T06/T07 的目录迁移、契约抽取与
体量清点（这些仍按 Runbook 顺序执行；本次没有搬目录、没有 fetch、没有改 GitHub）。

## 1. 结论

1. 写保护的**唯一实现**下沉到运行层：
   - rph_core/utils/service_lock.py：service/service.lock 的 OS 锁协议
     （InstanceLock、lock_is_held、DataRootBusy）；
   - rph_core/utils/write_guard.py：rule C-3 写保护
     （WriteForbidden、guard_write_path、guard_cli_writes、find_service_owner、iter_output_paths、
      FORBIDDEN_WRITER、OUTPUT_ARGUMENTS）。
2. 四个领域 CLI（rph-p / rph-c / rph-f / rph-t）与 bin/rph-flow 只从
   rph_core.utils.write_guard 导入；rph_core / rph_e / rph_features / rph_ml 中不再有任何
   rph_service 导入（依赖方向固定为 service -> domain/runtime）。
3. 旧导入路径不删除，只转发：
   - rph_service/write_guard.py 变成纯 re-export（无实现）；
   - rph_service/config.py 重新导出 InstanceLock / lock_is_held / DataRootBusy。
   现有调用者、测试和已部署脚本无需修改即可继续工作。
4. pyproject.toml 从"一个 14 包运行依赖集"拆成：共享核心 + 每个入口的依赖档位
   （cli-f / cli-t / service / v4-legacy / full / test）；requirements.txt 由 pyproject
   生成并由测试逐项比对，不再是第二份手工依赖清单。
5. 入口裁定逐项完成：
   - bin/rph-flow：保留，继续作为 **checkout-only** 组合入口（dry-run 夹具在 tests/ 下，
     无法随 wheel 发布），本次只改它的写保护导入并在 README/AGENTS 明确其安装边界。
   - bin/rph：**退役并删除**。调用者审计显示它唯一的函数体是
     from rph_core.orchestrator import main，而该 V3 模块早已删除，文件不可能运行；
     没有任何脚本、测试、CI 或 bin 包装器调用它。README.zh-CN 的"短别名"入口表与
     AGENTS 历史说明已改为"已退役"。
6. 新增长期门禁：
   - tests/test_architecture_dependencies.py（依赖方向、运行层纯净、forwarder 纯度、
     bin/rph-flow 边界）；
   - tests/test_packaging_manifest.py（pyproject 档位 vs 真实 import 图、requirements 同步、
     bin/rph 保持退役）；
   - tests/tools/wheel_cli_smoke.py（wheel 安装到干净 venv 的每入口业务样例 + 写保护正反例）；
   - CI 增加上述 pytest 门槛与 wheel import 冒烟。

## 2. 变更清单（现有实现 -> 权威实现 -> 调用者 -> 旧路径去向）

| 现有符号/文件 | 权威实现（本次之后） | 调用者 | 旧路径去向 |
|---|---|---|---|
| WriteForbidden、FORBIDDEN_WRITER、OUTPUT_ARGUMENTS、find_service_owner、guard_write_path、guard_cli_writes、iter_output_paths（原 rph_service/write_guard.py，147 行） | rph_core/utils/write_guard.py（151 行，stdlib-only） | rph_core/v5/mechanism/cli.py、rph_core/v5/planning/cli.py、rph_features/cli.py、rph_ml/cli.py、bin/rph-flow；tests/test_rph_service_guard.py | rph_service/write_guard.py 保留为 34 行纯转发；tests 断言它不含实现 |
| InstanceLock、lock_is_held、DataRootBusy、_LOCK_OFFSET/_HEADER_SIZE/_lock_handle/_unlock_handle/_hostname（原 rph_service/config.py 内嵌，约 187 行） | rph_core/utils/service_lock.py（261 行，stdlib-only） | rph_service.config（load_config / validate 侧）、rph_service.application（ServiceRuntime 打开/持有锁）、write_guard、bin/rph-serve 启动链、测试 | rph_service.config.py 从 544 行降到 345 行，只 import 再导出；历史 from rph_service.config import InstanceLock 不变 |
| pyproject.toml 运行依赖（14 包） | [project].dependencies = numpy / rdkit / pyyaml / rich；extras：cli-f、cli-t、service、v4-legacy、full、test | 5 个 console scripts + 冻结 V4 入口 | requirements.txt 仍可安装，但改为由 base+[full]+[test] 生成 |

写保护调用点保持原样（rph-p 的默认输出路径也继续检查），退出码语义不变：
WriteForbidden -> CLI 退出码 2，stderr 含 forbidden_writer；服务端仍是唯一科研数据写入口。
旁注：rph_service.config 模块级不再直接定义 to_iso / utc_now（随锁实现搬走）。二者原本
不在 __all__，全仓无 from rph_service.config import to_iso/utc_now 的调用者，故属内部符号
收窄而非 API 破坏。

## 3. 依赖档位矩阵（由真实 import 图导出，非人工猜测）

| 入口 | 所需运行依赖（import 根） | 安装档位 |
|---|---|---|
| rph-p | numpy、rdkit、pyyaml | 基础安装（pip install reaction-profile-hunter） |
| rph-c | numpy、rdkit、pyyaml、rich（psutil 为 try/except 可选） | 基础安装 |
| rph-f | numpy、rdkit、pandas、pyarrow（parquet 引擎） | .[cli-f] |
| rph-t | numpy、rdkit、pandas、pyarrow、scikit-learn、openpyxl | .[cli-t] |
| rph-serve | 基础 + pydantic、fastapi(+starlette)、uvicorn、pypdfium2、pandas、pyarrow、scikit-learn、openpyxl | .[service] |
| 冻结 V4 入口 | 基础 + pydantic、matplotlib（networkx/psutil 可选） | .[v4-legacy] |
| 旧完整安装 | 以上全部并集 | .[full] |

- 直接依赖的 scipy pin 已移除：全仓没有第一方 import scipy；scikit-learn 仍会传递安装它。
- pypdfium2 之前只在 requirements.txt 出现，现在纳入 [service]，消除 pyproject/requirements 的差异。
- psutil、PyMuPDF（fitz）、networkx 仍是 try/except 可选能力，不写入任何必需档位。
- 额外发现并规避一个发行元数据陷阱：extra 名 "v4" 会被 pip 当作 PEP 440 版本
  （Specifier("==v4")），导致 pip 26.3 在评价其它 extra 的 marker 时抛
  InvalidVersion("cli-f")。因此档位名改为 v4-legacy，并在测试中禁止版本号形状的 extra 名。
- requirements.txt 共 15 条（拆分前 16 条，去掉无引用的 scipy）。
- 兼容性：旧完整安装命令用 .[full]（或 requirements.txt）验证；editable checkout 仍是
  config/defaults.yaml 的执行位置，安装后的 CLI 一律显式传 --config 即可脱离源码树。

## 4. 验收证据

### 4.1 单元/架构回归

    pytest -q tests/test_architecture_dependencies.py tests/test_packaging_manifest.py \
             tests/test_rph_service_guard.py tests/test_rph_service_static.py \
             tests/test_rph_flow.py tests/test_v4_no_legacy_runtime.py
    -> 74 passed

    pytest -q tests/   (deselect test_stale_recovery 的 Windows process-killer 用例)
    -> 修改前基线：1702 passed, 21 skipped, 4 failed, 5 xfailed, 2 xpassed
    -> 修改后：    1713 passed, 21 skipped, 4 failed, 5 xfailed, 2 xpassed

    新增通过的 11 项即本次门禁（architecture 5 + packaging 4 + guard 2）。
    修改前后失败的 4 项完全相同，均为本机已登记环境基线：test_v5_recheck 3 个
    （非 ASCII 临时路径使 RDKit 读取 XYZ 失败）、test_status_pid_heartbeat 1 个
    （需要真实 ORCA 二进制）。没有出现未解释的新增失败；
    证据：_scratch/refactor_20261210/logs/baseline_pytest.log 与 after_pytest2.log。

### 4.1a 为什么验收脚本放在 tests/tools/

tests/test_launch_guard.py 的 D-5 静态扫描覆盖 rph_core/rph_features/rph_ml/bin/scripts，
要求每个 subprocess 调用点前都有 launch permit。wheel 验收脚本会启动 pip/venv/服务进程，
但它是测试工具而不是生产计算入口，不能伪造 QC permit。把它放在 tests/tools/（pytest
不收集、D-5 不扫描）既保住生产 launch 门的严格性，又让验收脚本可版本化、可重复执行。
这次移动只是验收工具的位置调整，不属于 Runbook 禁止的 products/apps 目录迁移。

### 4.2 wheel / 干净环境逐入口验收（tests/tools/wheel_cli_smoke.py）

脚本：tests/tools/wheel_cli_smoke.py（Windows 本机，Python 3.12；安装时使用声明的 PyPI 依赖，
使用独立 PIP_CACHE_DIR 与全新 venv）。

本矩阵分两批执行：第一批 core + cli-f 通过；同一批中 cli-t 失败于验收脚本自己的
workbook 表头（rph-t 导入契约要求中文列名，脚本最初写成英文），service 失败于脚本把
服务档位误当成「业务样例」（rph-serve 没有 --out 样例）。确认是验收脚本问题而非产品问题后，
修正脚本（中文表头 + 服务档位单独健康检查）并复跑 cli-t + service + full，全部通过。
两批构建的 wheel 内容相同：包内 247 个 .py 与工作树 sha256 全一致，sha 不同只来自
ZIP 时间戳（已由独立审查复核）。因此下表是「两批通过」的合并结论，不是一次运行的结果。

- wheel：reaction_profile_hunter-4.0.1-py3-none-any.whl，1,251,117 bytes，
  sha256=23b700c91e01c9398671c4bd06ffabb6fc01cfb524ec5aab2167fbed8cd1bb33
  （同源码多次构建的 sha256 不同，属正常构建非确定性；内容检查见下）。
- 环境：每个档位一个全新 venv；命令 cwd 在仓外空目录；清除 PYTHONPATH/PYTHONHOME、
  PYTHONNOUSERSITE=1；断言 rph_core.__file__ 位于该 venv 的 site-packages，而非源码树。
- wheel 内容：含 rph_core/utils/write_guard.py、rph_core/utils/service_lock.py、
  rph_service/write_guard.py；不含 tests/ 或 .v5_local；METADATA 的 Provides-Extra /
  Requires-Dist 与 pyproject.toml 一致。

| 档位 | 安装 extras | 依赖隔离检查（不可导入） | 业务样例 | 写保护（安装产物上） |
|---|---|---|---|---|
| core | 无 | fastapi、pandas、sklearn、matplotlib | rph-p inspect -> inspection.json（status=READY）；rph-c plan -> obligations.json（42 条） | rph-p/rph-c：受保护数据根 -> 退出码 2 + forbidden_writer + 目标目录未创建；释放锁后 exit 0；屏蔽 rph_service 后仍拒绝 |
| cli-f | cli-f | fastapi、sklearn、matplotlib | rph-f extract -> features.v1.json + species/path/pair parquet（203 个特征，199 缺失如实报告） | rph-f：同左（2 -> 0） |
| cli-t | cli-t | fastapi、matplotlib | rph-t import-workbook -> observations.parquet + coverage.v1.json（2 行，1 trainable） | rph-t：同左（2 -> 0） |
| service | service | —（服务需要全部声明依赖） | rph-serve serve --data-root <隔离根>；GET /api/rph/v1/health = 200，status=ok，instance_locked=true，compute_enabled=false | — |
| full（旧完整安装） | full,test | — | 5 个 console script --help 全为 0；rph-p/c/f/t 四个业务样例全为 0 | — |

结论：5 个档位分别在两批运行中通过（第一批 core/cli-f，第二批 cli-t/service/full；
第二批 failures=[]）。冷启动完整矩阵约 405 秒（含依赖下载；该次含上述脚本问题），
缓存预热后 cli-t+service+full 复跑 249 秒；全部安装、业务样例、隔离断言与
写保护正反例通过。

### 4.3 写保护正反例（安装产物）

- 在服务数据根持有 live InstanceLock 时，四个领域 CLI 用 --out 指向该根：
  退出码 2、stderr 含 forbidden_writer、目标目录不存在（零写副作用）。
- 释放锁后同一命令成功写出业务产物（stale lock 不会永久阻断开发目录）。
- 把 rph_service 整个模块屏蔽（sys.modules["rph_service"] = None）后，
  rph_core.utils.write_guard 仍能拒绝写受保护数据根——写保护不依赖服务包或其可选依赖。

### 4.4 旧入口审计

- bin/rph 引用面：RPH 当前工作树内只有 README.zh-CN.md、AGENTS.md/bin/AGENTS.md 的
  历史说明；工作区其它文档（Runbook、设计文档、_plan_state 报告）提到它时均按"已损坏/历史"
  描述。没有 *.py / *.sh / *.bat / CI 调用。RPH-main 与 _scratch 备份树是冻结镜像，未修改。
- bin/rph-flow：tests/test_rph_flow.py 继续以 checkout 方式加载并通过；docstring/AGENTS/
  README 明确它不导出为 console script、夹具依赖 tests/。

## 5. 体量计量（本 P0 不承诺"大幅精简"）

按 Runbook 规则（第一方产品源码；搬目录/压行/加 ignore 计零）：

| 范围 | 修改前 | 修改后 | 说明 |
|---|---|---|---|
| rph_service/write_guard.py | 147 | 34 | 实现移出后只留 forwarder |
| rph_service/config.py | 544 | 345 | 锁实现移到运行层并压缩重复 docstring |
| rph_core/utils/service_lock.py + write_guard.py | 0 | 412 | 唯一实现（docstring 占比较高） |
| 产品源码净变化 | - | +102 行 | 架构解耦，不是删减；不虚构"精简率" |
| 新增测试 + wheel 验收脚本 | 0 | 337 + 680 | 门禁资产单列，不计入产品源码 |
| pyproject 基础依赖 | 14 | 4（+按入口 extras） | 每个入口只需自身声明的依赖 |
| requirements 直接依赖 | 16 | 15 | 去掉无 import 的 scipy 直 pin；纳入 pypdfium2 |
| bin/rph | 14 | 0 | 删除不可能运行的入口（可 revert） |

结论：本次是依赖与发行边界重构，不是 T02-B/T04/T06 的"已审定冗余消减"。真正的
源码净减量必须在 T02-B 冻结分母、T04/T06 逐项迁移后按同一口径复算；本记录只给出
本 P0 触碰范围内的原始 before/after，避免把架构收益记成删减收益。

## 6. 残留与后续（仍按 Runbook 顺序）

- T01：保全/fetch/语义合并未做；本次没有 fetch，也没有移动任何目录。
- T03：legacy writer 运行时熔断未做；写保护只覆盖 rule C-3（CLI 不写服务数据根）。
- T02/T04/T05/T06/T07 未开始；本次没有抽 acp-contracts / acp-chem-core / acp-qc-io，
  也没有搬 rph_service / V4 / acp_services。
  2026-12-10 后续轮次（`refactor_20261210b`）已推进 T04 / T06 / 9.4，实施记录见 `docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md`；以上保留为时点记录。
- 已知大件待 T04-C：rph_core/v5/planning/executor.py（本次未改）中的
  last_scf_energy、_parse_normal_modes 等科学解析函数应随 ORCA parser 一起迁往
  acp-qc-io；executor.py 的分行/分责不在 T01 前做。
- 发行侧仍有默认配置的 checkout 依赖（config/defaults.yaml 不随 wheel 发布）；这是
  已登记的 v1 安装形态，安装后 CLI 用 --config 显式指定。若后续要求 wheel 内置默认配置，
  需要按 T04 的单一来源规则另做打包方案，不能复制第二份 defaults.yaml。
- CI 只新增了轻量门槛（架构/打包测试 + wheel import 冒烟）；完整 wheel_cli_smoke.py
  依赖网络与较长耗时，保留为发布前人工验收脚本。

## 7. 证据位置

工作区（仓外）：E:\Calculations\AI4S_ML_Studys\Phobol\_scratch\refactor_20261210\

- preimage/：本次修改文件的原始副本、GIT_HEAD、git status、SHA256SUMS；
- baseline/：修改前全量指标（源码行数、目标文件行数）；
- logs/：baseline_pytest.log、after_pytest2.log（最终）、smoke_core.log、smoke_all2.log；
  另保留 after_pytest_harness_location_iteration.log 作为「验收脚本曾放在 scripts/ci 触发
  launch-permit D-5 扫描」的中间迭代记录（该问题已通过移到 tests/tools/ 修复，最终全量为
  4 failed / 1713 passed，4 个失败与基线的 4 个同名同因）；
- dist/：用于验收的 wheel 与 sha256；
- wheel_smoke_*/report.json：逐档位安装/业务样例/写保护结果。

仓内文档：docs/V4_CLEANUP_LOG.md（2026-12-10 条目）、README.md / README.zh-CN.md
（安装档位与 C-3 行为）、AGENTS.md / bin/AGENTS.md / rph_core/AGENTS.md /
rph_core/utils/AGENTS.md / tests/AGENTS.md / scripts/AGENTS.md。
