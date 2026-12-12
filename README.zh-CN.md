# ReactionProfileHunter

[English](README.md) | [中文](README.zh-CN.md)

<div align="center">

**产物驱动的 DFT 反应机理探索流水线 (S0-S4)**

[![Version](https://img.shields.io/badge/version-4.0.0-blue.svg)](https://github.com/PengYangchao0808/ReactionProfileHunter)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Code Style](https://img.shields.io/badge/code%20style-agents%20ready-success.svg)](AGENTS.md)

</div>

> **项目统计：** 五个 RPH 包（`rph_core`、`rph_e`、`rph_features`、`rph_ml`、`rph_service`，共 247 个 Python 文件）约 10.1 万行第一方产品源码，2026-12-10 按非空、非注释行计量（计入 Tier-0 内核之前），另加三个 Tier-0 内核 | **开发指南：** 参见 [AGENTS.md](AGENTS.md) 了解代码规范

## 首屏速览（First screen）

| 问题 | 回答 |
|---|---|
| **这是什么？** | ReactionProfileHunter (RPH) 是产物驱动的 DFT 反应机理流水线（冻结的 V4，S0-S4），也是 V5 后端包的所在仓库：机理（RPH-P）、规划/执行（RPH-C）、特征提取（RPH-F）、标签/训练（RPH-ML）、RPH-E、本地 RPH Service 与三个 Tier-0 内核；它是唯一的科学后端，ACP 是前端。 |
| **如何安装？** | 在 checkout 内：`pip install -e .`（核心：`rph-p` + `rph-c`）、`pip install -e ".[cli-f]"`、`".[cli-t]"`、`".[service]"`（增加 `rph-serve` 与 `rph-compute`）、`".[v4-legacy]"`、`".[full]"`、`".[test]"`。三个 Tier-0 内核自动打包在内。依赖齐备时，直接克隆、不安装也可运行（`python -m ...` 与 `bin/` 封装会把仓库根目录加入 `sys.path`）。 |
| **一条受支持的命令**（无需 QC 二进制、无需数据根、无需输入文件） | `python -m rph_service.compute_cli --json capabilities`——在 stdout 上只打印一行 JSON。领域 CLI 示例（仓库自带合成反应图）：`bin/rph-c plan --graph tests/v5_fixtures/planning/synthetic_graph.json --level L2 --out <dir>`。 |
| **源码归谁所有？** | QCcalc Team（`pyproject.toml` 的 `[project] authors`）；仓库 <https://github.com/PengYangchao0808/ReactionProfileHunter>。 |

---

## 项目简介

ReactionProfileHunter (RPH) 是一个**产物驱动**的自动化 DFT 反应机理探索流水线（S0-S4），专注于有机反应的过渡态搜索与几何优化。自第 3/4 轮起，它同时承载本仓库的 V5 层后端包——RPH-E、RPH-P、RPH-C、特征提取（RPH-F：`rph_features/`、`rph-f`）、标签与训练（RPH-ML：`rph_ml/`、`rph-t`）——以及本地 RPH Service，并自 2026-12-10 起包含三个 Tier-0 内核。因此特征提取与 ML 训练是本仓库的一等公民包；V4 时代的外部配套包 `RPH_Postprocess` 已成为历史（见下文"特征提取与 ML 训练"）。

### 核心功能

- **产物驱动策略**：从产物分子出发，自动逆向搜索反应路径
- **五阶段 DFT 流水线**：机理验证 -> CENSO-LITE 构象搜索 -> PEB 逆向扫描 -> 低级别计算 -> 高精度计算
- **固定理论协议**：CREST/GFN2 + B97-3c SP (S1)、ORCA B97-3c -> r2SCAN-3c (S3)、ORCA M062X -> ORCA wB97M-V (S4)
- **多引擎支持**：Gaussian、ORCA、xTB、CREST
- **基于清单的断点恢复**：每结构失败隔离
- **WSL 实时状态查看**（`rph_watch`）
- **仅数据集入口**：不支持 SMILES 模式

### 使用场景

- 有机反应机理研究（环加成、重排、取代等）
- 过渡态结构预测与验证
- 反应数据库构建与高通量筛选
- 反应性质的机器学习研究（特征由本仓库的 `rph-f` / `rph_features` 提取，标签与训练由 `rph-t` / `rph_ml` 完成）

---

## 主要特性

### V4 架构 — 固定 S0-S4 流水线

V4 流水线以清晰、可重复的协议取代了 V3 的 Berny/QST2/IRC 救援链和 SMILES 入口：

| 阶段 | 协议 | 详情 |
|------|------|------|
| S0 | 可信数据集机理验证 | 读取 Reaxys 清洗后的 CSV；解析成键、原子映射、反应类型 |
| S1 | CENSO-LITE 构象搜索 | CREST/GFN2 采样 + ORCA B97-3c SP 排序 + xTB mRRHO。无 DFT OPT/FREQ。 |
| S2 | PEB 逆向扫描 | 从 S1 选定构象出发的 xTB 势能面成键扫描；生成 TS 初猜和中间体 |
| S3 | 低级别计算 | ORCA B97-3c OPT/OptTS + Freq；ORCA r2SCAN-3c SP（CPCM 丙酮） |
| S4 | 高精度计算 | ORCA M062X OPT/OptTS + Freq；ORCA wB97M-V SP（CPCM 丙酮） |

流水线流程：

```
CSV 反应记录 -> S0（机理） -> S1（CENSO-LITE） -> S2（PEB）
                                                      |
                                                      v
                                      S3（B97-3c OPT + r2SCAN-3c SP）
                                                      |
                                                      v
                                      S4（M062X OPT + wB97M-V SP）
                                                      |
                                                      v
                                      RPH-F / RPH-ML（本仓库内；V4 时代的
                                        外部 RPH_Postprocess 已成为历史）
                                        -> 特征（`rph-f`）、ML 数据集（`rph-t`）
```

历史说明：V4 时代 S4 之后的步骤由外部配套包 `RPH_Postprocess`（命令 `rph-features extract`）承担。自第 3/4 轮起，
特征提取与 ML 训练是本仓库的一等公民包（`rph_features/` / `bin/rph-f`、`rph_ml/` / `bin/rph-t`）；
受支持的命令是下文"V5 第一阶段"与"特征提取与 ML 训练"列出的 V5 命令。

### 已移除的 V3 功能

以下 V3 能力不属于 V4：

- SMILES 模式入口（已移除；仅接受 CSV 数据集）
- Berny / QST2 救援 / IRC 验证链
- S1 DFT OPT 或 DFT SP（S1 仅做 CENSO-LITE）
- 双阶段构象漏斗（GFN0 -> GFN2 -> DFT）
- 路易斯酸校准子系统
- `reaction_profiles` 配置段
- DR 聚合器和 condition_feature_merger
- `QCTaskRunner` 和旧版 `CheckpointManager`
- S4 作为特征提取（现在是高精度 QC）

### 技术亮点

- **分子自治架构**：每个分子独立管理其计算目录（S1_ConfSearch/[molecule]/）
- **每结构失败隔离**：S4 任务失败不会删除或覆盖可用的 S3 输出
- **基于清单的交接**：每个阶段写入版本化清单；下一阶段读取它
- **沙盒隔离执行**：每个量子化学任务在独立沙盒中运行
- **`pipeline.state` 驱动的可恢复性**：重新运行相同命令即可继续

---

## 项目结构

```
ReactionProfileHunter/
├── rph_core/              # 核心源码 — 仅使用绝对导入
│   ├── v4_orchestrator.py # V4 流水线编排 + CLI（V4Orchestrator）
│   ├── __main__.py        # python -m rph_core 入口
│   ├── v4_watch.py        # WSL 实时状态查看器
│   ├── scheduling/        # 批处理调度与任务编排
│   ├── steps/             # S0-S4 步骤实现
│   │   ├── conformer_search/  # S1 CENSO-LITE 引擎
│   │   ├── mechanism_classifier/  # S0 机理验证
│   │   ├── step2_retro/       # S2 PEB 扫描器
│   │   ├── step3_lowlevel/    # S3 低级别 QC（B97-3c / r2SCAN-3c）
│   │   ├── step4_highlevel/   # S4 高精度 QC（M062X / wB97M-V）
│   │   └── stage_calculator.py  # S3/S4 通用的 OPT+SP+FREQ 分发
│   └── utils/             # QC/IO/检查点基础设施
│       ├── qc_interface.py     # 所有 QC 调用均经由此处
│       ├── v4_checkpoint.py    # V4 基于清单的检查点
│       ├── qc_jobs.py          # QC 作业规范映射
│       └── qc_models.py        # QC 数据模型
├── rph_e/                # RPH-E：文献图、工作区、评审、映射（库）
├── rph_features/         # RPH-F：本征特征（bin/rph-f）
├── rph_ml/               # RPH-ML：标签、折划分、训练（bin/rph-t）
├── rph_service/          # RPH Service：科研数据的唯一写入者（rph-serve、rph-compute）
├── acp_contracts/        # Tier-0 内核：契约（规范化、crosswalk、遗留哈希包装）
├── acp_chem_core/        # Tier-0 内核：单位、几何、身份、AtomUID 映射、原子映射处理
├── acp_qc_io/            # Tier-0 内核：只读 ORCA 文本解析
├── contracts/            # acp_contracts 的跨语言 schema 源（JSON Schema、向量、crosswalk）
├── packages/             # 三个内核的分发项目（packages/acp-*）
├── bin/                  # CLI 封装（sys.path + main()）
│   ├── rph-p, rph-c, rph-f, rph-t   # V5 领域 CLI（安装后为 console script）
│   ├── rph-serve         # 本地服务（FastAPI/uvicorn，/api/rph/v1）
│   ├── rph-compute       # ComputePort 命令行（仅离线回放 / dry run）
│   ├── rph-flow          # 仅限 checkout 的组合脚本（E -> P -> C -> F -> ML）
│   ├── rph_run           # 冻结的 V4 入口（仅用于复现历史运行）
│   └── rph_watch         # WSL 实时状态查看器（冻结的 V4）
│   # 说明：bin/rph 短别名入口已于 2026-12-10 退役（它 import 的 rph_core.orchestrator
│   # 已随 V3 清理删除，无法运行）；请使用 bin/rph_run 或 python -m rph_core。
├── config/               # 运行时配置（唯一数据源）
│   ├── defaults.yaml     # 所有配置键
│   └── templates/        # Gaussian .gjf/.com 模板
├── tests/                # pytest 测试套件（扁平布局；见 tests/AGENTS.md）
│   ├── conftest.py       # 将仓库根目录加入 sys.path
│   └── fixtures/         # 静态测试数据
├── scripts/              # 工具脚本与 CI 工具
│   ├── ci/check_imports.py   # 导入风格检查门控
│   └── *.py / *.sh           # 数据构建、分析
├── rph_benchmark/        # 独立评估套件
│   ├── confsearch/       # 构象搜索协议基准测试
│   └── dft_theory/       # DFT 方法基准测试
├── docs/                 # 设计文档与分析报告
├── AGENTS.md             # V4 智能体编码指南
├── README.md             # 英文版
└── README.zh-CN.md       # 中文版
```

---

## 快速开始

### 系统要求

| 组件 | 要求 |
|------|------|
| 操作系统 | Linux（推荐 Ubuntu 20.04+ 或 CentOS 7+） |
| Python | 3.11 或更高版本（由 `pyproject.toml` 强制） |
| 内存 | 至少 16 GB（推荐 64 GB） |
| CPU | 多核处理器（推荐 16 核以上） |

### 依赖的量子化学软件

V4 完整运行 S0-S4 需要以下全部软件：

- ORCA — S1 B97-3c 排序以及全部 S3/S4 DFT 任务
- xTB — S1 mRRHO 热化学、S2 PEB 扫描
- CREST — S1 构象采样

### 安装

1. **克隆仓库**
   ```bash
   git clone https://github.com/PengYangchao0808/ReactionProfileHunter.git
   cd ReactionProfileHunter
   ```

2. **以可编辑模式安装包（Python 3.11+）**。每个命令行入口有独立的依赖档位，领域 CLI 不需要整套
   Web/ML 依赖即可运行：
   ```bash
   pip install -e .                 # 核心：rph-p + rph-c
   pip install -e ".[cli-f]"        # + rph-f（pandas/pyarrow 表格）
   pip install -e ".[cli-t]"        # + rph-t（pandas/pyarrow/scikit-learn/openpyxl）
   pip install -e ".[service]"      # + rph-serve、rph-compute 及全部科研命令
   pip install -e ".[v4-legacy]"    # 冻结 V4 入口的依赖（在 checkout 内运行 bin/rph_run；不导出）
   pip install -e ".[full]"         # 完整运行依赖（拆分前的完整安装）
   pip install -e ".[test]"         # + pytest（可与其他档位组合）
   ```

   推荐使用可编辑安装：流水线按仓库位置解析 `config/defaults.yaml`，因此仓库目录必须是执行位置；
   安装后的 CLI 可显式传入 `--config`。`pip install -r requirements.txt`（不安装打包元数据）仍然可用，
   该文件由基础依赖与 `[full]` + `[test]` 档位生成。

   安装的发行版名为 `reaction-profile-hunter`，提供 `rph_core`、`rph_e`、`rph_features`、
   `rph_ml`、`rph_service` 五个包与三个 Tier-0 内核（`acp_contracts`、`acp_chem_core`、
   `acp_qc_io`；由同一份源码自动打包，无需单独安装），以及 `rph-p`、`rph-c`、`rph-f`、`rph-t`、
   `rph-serve`、`rph-compute`
   命令行入口（后两者的依赖由 `[service]` 档位提供；`rph_benchmark/` 为仓库内部基准，不随包发布）。`bin/rph-flow` 是**仅限 checkout** 的
   组合入口：它不是安装后的 console script，必须在仓库内以 `python bin/rph-flow ...` 运行。

   C-3 规则：`rph-p`、`rph-c`、`rph-f`、`rph-t` 与 `bin/rph-flow` 拒绝写入由运行中
   `rph-serve` 持有的数据根（`forbidden_writer`，退出码 2）；临时开发目录仍可写。该检查位于
   `rph_core/utils/write_guard.py`，不依赖 Web 框架。ComputePort（`rph-compute`）使用自己的
   退出类别 0-5：同一条件（`WriteForbidden`）在那里映射为退出码 **5**，而不是 2（见下文"ComputePort"）。

3. **配置量子化学软件路径**

   编辑 `config/defaults.yaml`，填入已安装软件的路径：
   ```yaml
   executables:
      orca:
       path: "/path/to/orca/orca"
       ld_library_path: "/path/to/orca"
     xtb:
       path: "/path/to/xtb/bin/xtb"
     crest:
       path: "/path/to/crest/crest"
   ```

4. **验证安装**
   ```bash
   python -m pytest -q
   ```

### 基础使用

#### 命令行入口（仅数据集模式）

V4 不接受 SMILES 输入。必须提供经过清洗的 Reaxys CSV 数据集：

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001
```

#### 部分流水线运行

使用 `--stop-after` 仅运行选定阶段：

```bash
# 仅运行 S0 到 S1（构象搜索）
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s1

# 运行到 S3（跳过高精度 S4）
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s3
```

恢复运行默认采用严格策略。如果已完成阶段与当前科学配置不一致，RPH 会在启动
QC 前停止并报告差异，需要显式选择后续动作：

```bash
# 从 S1 重新计算，并使 S2-S4 失效
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s2 --recompute-from s1

# 保留已完成的 S0/S1 产物，从 S2 开始新计算
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s2 --resume-policy use-existing-upstream --start-from s2
```

首次运行会将配置冻结到 `run.config.json`。所有可恢复的阶段及变体状态统一存储在
`pipeline.state`；旧 `.rph/checkpoint.json` 仅做只读迁移。

#### WSL 实时状态查看

在另一个终端中监控运行进度：

```bash
bin/rph_watch --output ./Output/RXN_000001 --watch
```

#### 自定义配置

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --config config/custom.yaml
```

#### Python API

```python
from pathlib import Path
from rph_core.v4_orchestrator import V4Orchestrator
from rph_core.steps.mechanism_classifier.s0_record import load_s0_reaction_record

record = load_s0_reaction_record(Path("data/trusted_reactions.csv"), "RXN_000001")
orchestrator = V4Orchestrator()
result = orchestrator.run(record, Path("./Output/RXN_000001"), stop_after="s4")
if result.get("success"):
    print(f"流水线完成。清单: {result}")
```

#### 入口方式汇总

| 方式 | 命令 | 说明 |
|------|------|------|
| CLI 脚本 | `bin/rph_run --csv <file> --rx-id <id> --output <dir>` | 自动将仓库根目录加入 sys.path |
| 已退役 | `bin/rph`（原 V4 短别名） | 2026-12-10 退役：原实现 import 已删除的 `rph_core.orchestrator`；请使用 `bin/rph_run` |
| Python 模块 | `python -m rph_core --csv <file> --rx-id <id> --output <dir>` | 相同参数，依赖 Python 路径 |
| 程序化调用 | `V4Orchestrator().run()` | 完全控制，返回 dict |

---

## 详细文档

### 架构概述

V4 是基于清单交接的串行流水线：

```
  CSV 行
     |
     v
S0_Mechanism/mechanism.json -- forming_bonds、反应类型、原子映射
     |
     v
S1_ConfSearch/product/manifest.json -- selected.xyz、构象候选、能量
     |
     v
S2_PEB/manifest.json -- peb_peak（TS 初猜）、intermediate_seed、扫描轮廓
     |
     v
S3_LowLevel/manifest.json -- 每结构 opt、freq、sp 结果
     |
     v
S4_HighLevel/manifest.json -- 每结构高精度 opt、freq、sp 结果
     |
     v
pipeline.result.json -- 最终摘要
```

各阶段是幂等的。每个阶段写入其清单和签名。重新运行相同命令会复用有效检查点，仅重新执行未完成的阶段。

### 阶段间交接

| 来源 | 目标 | 产物 |
|------|------|------|
| S0 记录 | S1 | forming_bonds（映射空间）、reaction_type |
| S1 清单 | S2 | `selected.xyz`、构象能量 |
| S2 清单 | S3 | `peb_peak`（TS 初猜）、`intermediate_seed`、forming_bonds（XYZ 索引） |
| S3 清单 | S4 | 每结构 opt/sp/freq 结果、opt_xyz、状态、usable_for_ml |
| S4 清单 | 历史：外部 `RPH_Postprocess`（V4 时代） | 高精度能量、优化几何、频率数据。当前受支持的仓库内特征路径是 V5 路径（RPH-F 的 `bin/rph-f extract` 读取 `qc_asset.v1.json` 资产），见下文"特征提取与 ML 训练" |

### 理论协议

```
S1: CREST/GFN2 构象采样
    + ORCA B97-3c 单点排序
    + xTB GFN1 mRRHO 热化学
    无 DFT 优化或 DFT 单点用于几何精化。

S3: ORCA B97-3c OPT（最小值）/ OptTS（TS）+ 独立 Freq（仅 TS）
    -> ORCA r2SCAN-3c SP
    溶剂: CPCM(丙酮)

S4: ORCA M062X/def2-SVP OPT / OptTS + 独立 Freq（仅 TS）
    -> ORCA wB97M-V/def2-TZVPP SP
    溶剂: CPCM(丙酮)
```

所有方法、路径、资源和超时均在 `config/defaults.yaml` 的 `theory.s3_low_level` 和 `theory.s4_high_precision` 中定义。

### 输出契约

流水线生成以下权威文件：

```
Output/<rx_id>/
├── S0_Mechanism/mechanism.json
├── S1_ConfSearch/product/manifest.json
├── S2_PEB/manifest.json
├── S3_LowLevel/manifest.json
├── S4_HighLevel/manifest.json
├── pipeline.state
├── pipeline.result.json
├── rph_v4.log
```

`forming_bonds` 在 S0 清单中是权威的，使用基于 0 的 XYZ 索引。每个 S3/S4 结构记录保留输入几何、优化几何（如有）、输出文件、能量、状态和 `usable_for_ml`。

### 输出目录示例

```
Output/RXN_000001/
├── .rph_schema.json
├── pipeline.result.json
├── pipeline.state
├── rph_v4.log
├── S0_Mechanism/
│   ├── mechanism.json
├── S1_ConfSearch/
│   ├── product/
│   │   ├── manifest.json
│   │   ├── selected.xyz
│   │   └── raw_censo/
│   └── manifest.json
├── S2_PEB/
│   ├── manifest.json
│   ├── scan_profile.json
│   ├── ts_guess.xyz
│   └── intermediate.xyz
├── S3_LowLevel/
│   ├── manifest.json
│   ├── status.json
│   ├── events.jsonl
│   ├── product/
│   │   ├── opt/
│   │   └── sp/
│   ├── product_int/
│   │   ├── opt/
│   │   └── sp/
│   └── product_ts/
│       ├── opt_ts/
│       ├── freq/
│       └── sp/
├── S4_HighLevel/
│   ├── manifest.json
│   ├── status.json
│   ├── events.jsonl
│   ├── s4.log
│   ├── product/
│   │   ├── opt/
│   │   └── sp/
│   ├── product_int/
│   │   ├── opt/
│   │   └── sp/
│   └── product_ts/
│       ├── opt_ts/
│       ├── freq/
│       └── sp/
```

### 特征提取与 ML 训练（本仓库内）

自第 3/4 轮起，特征提取与标签/训练是本仓库的一等公民包：RPH-F（`rph_features/`、`bin/rph-f`）与
RPH-ML（`rph_ml/`、`bin/rph-t`）。它们读取 V5 交换文件（`reaction_graph.v1.json`、`qc_asset.v1.json`、
`observations.parquet`），因此不需要单独的软件包，也不需要外部配套包：

```bash
bin/rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> --out <dir>
bin/rph-t import-workbook --workbook <workbook.xlsx> --out <dir>
bin/rph-t fit     --observations <observations.parquet> --features <feature-dir> --out <dir>
```

`rph-f extract` 写出 `features.v1.json`、`feature_provenance.v1.json` 以及
`species_features.parquet` / `path_features.parquet` / `pair_features.parquet` 表；`rph-t` 写出
`observations.parquet`、折分配与折外预测表、`coverage.v1.json` 与 `models.v1.json`
（见下文"V5 第一阶段"及 [`AGENTS.md`](AGENTS.md) 的"Final architecture"）。

历史说明：V4 时代这些步骤交给外部配套包 `RPH_Postprocess`（命令
`rph-features extract --rph-run <run> --output <dir>`，产物为
`features_raw.csv` / `features_mlr.csv` / `feature_meta.json`）。该配套包不属于本仓库，
也不再是受支持的路径；受支持的是上面的命令。

### V5 第一阶段 — 硝酮 [3+2] 全表机理计算与训练

V5 第一阶段把 V4 的单反应流水线扩展为四条资产驱动的工作流：化学定义（**P**）、
理论级别规划/执行（**C**）、独立本征特征（**F**）、标签与训练（**T**）。四线通过
版本化文件交换（`reaction_graph.v1.json`、`qc_asset.v1.json`、
`*_features.parquet`、`observations.parquet`），schema 统一定义在
`rph_core/v5/contracts.py`。

```bash
# 四个 CLI 入口（bin/ 下为薄壳）
bin/rph-p compile --candidates <structure_candidates.v1.json> --edits <approved_edits.v1.json> \
                  --template "[3+2]" --out <dir>
bin/rph-c plan    --graph <reaction_graph.v1.json> --level L2 --out <dir>
bin/rph-c run     --graph <reaction_graph.v1.json> --obligations <obligations.json> \
                  --out <dir> --dry-run
bin/rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> --out <dir>
bin/rph-t import-workbook --workbook <workbook.xlsx> --out <dir>
bin/rph-t fit     --observations <observations.parquet> --features <feature-dir> --out <dir>
```

**dry-run** 执行器只写符合契约的 QC 资产与确定性合成证据，不会启动 ORCA/CREST/xTB；
它的作用是让 P→C→F→T 在没有算力时也能集成与测试。真实 L4 构象、L2 标准机理、
L3 快速路径搜索、L1 锚点作业将在 WSL/HPC 上执行。

合成夹具上的端到端演示：

```bash
python scripts/v5/m0_demo.py --out .v5_local/m0_demo
```

文档：[`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md)
（计划）、[`docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md)
（交换格式）、[`docs/V5_STAGE1_IMPLEMENTATION_REPORT.md`](docs/V5_STAGE1_IMPLEMENTATION_REPORT.md)
（实现状态与 M0 验证）。

### Tier-0 内核（runbook T04）

三个导入包位于仓库根目录，与 `rph_core`、`rph_e`、`rph_features`、`rph_ml`、`rph_service` 并列，
因此纯 checkout 无需安装即可使用（`python -m ...` 与 `bin/` 封装都能看到它们）。它们承载的是
**搬移过来的**既有纯函数——不引入新化学，不做重新哈希。

| 内核 | 是什么 |
|---|---|
| `acp_contracts/` | 契约：具名规范化算法 `acp.canonical-json.v1+sha256`、数据驱动的遗留 ID/状态 crosswalk、生成的 Pydantic 模型，以及逐字复现三种 LEGACY 算法（JCS / V5 canonical / service sorted JSON）的具名包装。既有 ID 与摘要绝不重新哈希。 |
| `acp_chem_core/` | 化学与几何：CODATA 2018 单位、三维几何（Kabsch，默认 `allow_reflection=False`）、六级身份（`charge=None` / `multiplicity=None` 保持为 `None`）、AtomUID <-> 源位置 <-> XYZ 的可逆映射、纯原子映射处理。RDKit 只在 `acp_chem_core.topology` 中导入。 |
| `acp_qc_io/` | 只读 ORCA 文本解析：每个解析器返回 `ParseResult[T]`，带 `parse_state`（`complete` / `partial` / `failed`）、`source_sha256`、诊断与终止证据。截断或缺失的段落绝不会伪造 `0.0` / `None` 成功；热化学必须显式给出 `ThermoProtocol`；解析器从不给出科学裁决。 |

- **纯净度。** 内核不导入任何 `rph_*` 包，也不使用 `subprocess`、`sqlite3`、`argparse` / `click`、
  环境变量、`print`、网络或相对父目录路径。分层门禁允许的内核间依赖只有
  `acp_chem_core -> acp_contracts` 与 `acp_qc_io -> acp_contracts` / `acp_chem_core`，
  且各自在自己的 `pyproject.toml` 中声明。领域包可以导入内核，反向绝不成立。
  由 `tests/test_kernel_layering.py` 与各内核自己的纯净度测试共同强制。
- **位置。** `packages/acp-contracts/`、`packages/acp-chem-core/`、`packages/acp-qc-io/` 是三个
  可独立构建的分发项目（`pyproject.toml`，其中 `package-dir = {"" = "../.."}`，以及 README、测试）；
  跨语言 schema 源是 `contracts/`（JSON Schema、黄金向量、
  `crosswalk/legacy-status-crosswalk.v1.json`）。根发行版
  （`pip install reaction-profile-hunter`）从这同一份源码打包三个内核。独立内核 **sdist 目前
  不是受支持的产物**（仅 wheel）。模块与函数名见 `packages/<name>/README.md`。
- **测试**（各内核自己的套件；根目录 `tests/` 套件不收集它们，只保留分层门禁）：

  ```bash
  python -m pytest -q packages/acp-contracts/tests
  python -m pytest -q packages/acp-chem-core/tests
  python -m pytest -q packages/acp-qc-io/tests
  ```

### ComputePort（runbook T06）

`rph-compute`（console script `rph_service.compute_cli:main`，checkout 封装 `bin/rph-compute`，
也可 `python -m rph_service.compute_cli`）是 RPH Service 控制面的协议前端：六个命令
`capabilities` / `status` / `collect` / `submit` / `resume` / `cancel`。

- **仅离线回放与 dry run。** `real` 被拒绝（退出类别 2）；ComputePort 没有通往真实计算的许可路径，
  `rph-compute` 自身从不启动计算任务。
- **唯一写入口。** 每次状态变更都经 `rph_service.application.execute_command`；一个静态提供方
  （`rph-c`），无回退。按 `request_id` 幂等：同一载荷重放已记录的结果，同一 id 配不同载荷即为冲突
  （退出类别 2）。
- **信封。** `--json` 在 stdout 上只打印一行 JSON，含七个顶层键（`schema_version`、`command`、`ok`、
  `exit_code`、`error`、`request_id`、`data`）；日志走 stderr。
- **进程内 CLI 是短寿命的单写入者。** `rph-serve` 持有数据根期间，`submit` / `resume` / `cancel`
  返回退出码 4（请改用 HTTP）；`status` / `collect` 以只读方式工作，可与运行中的服务并存。
- **HTTP。** `POST /api/rph/v1/compute` 与 `GET /api/rph/v1/compute/capabilities`，
  位于与其余 `/api/rph/v1` 相同的 FastAPI 接口上；HTTP 状态码跟随退出类别
  （0 -> 200、1 -> 500、2 -> 400（特定错误码为 401 / 403 / 404 / 409）、3 -> 422、4 -> 503、5 -> 410）。

```bash
# 无需数据根、无需输入文件、无需 QC 二进制
python -m rph_service.compute_cli --json capabilities

# 其余五个命令面向某个服务数据根
python -m rph_service.compute_cli --json --data-root <root> --token=<token> \
    submit --request-id req-1 --capability-id qc.geometry_opt@L2 --execution-mode dry_run --graph graph.json
python -m rph_service.compute_cli --json --data-root <root> --token=<token> status --request-id req-1
python -m rph_service.compute_cli --json --data-root <root> --token=<token> collect --request-id req-1
python -m rph_service.compute_cli --json --data-root <root> --token=<token> \
    cancel --request-id stop-1 --run-id req-1 --reason "..."
```

| 退出码 | 含义 |
|---|---|
| 0 | 命令已被处理——**不等于**"科学上通过"（结果在 `data` 中） |
| 1 | 程序错误（保留日志，不要自动重试） |
| 2 | 契约或参数错误（JSON 无效、未知命令/能力、被拒绝的执行模式、请求冲突） |
| 3 | 科学校验失败；禁止自动重试 |
| 4 | 暂时的外部故障（数据根被占用、数据库被锁）：可用同一 `request_id` 重试 |
| 5 | 退役写入者的写操作被禁止（`WriteForbidden`）。领域 CLI `rph-p` / `rph-c` / `rph-f` / `rph-t` / `rph-flow` 在同一条件下仍为退出码 2。 |

`rph-compute` 随 `[service]` 档位安装（其写命令会触达 F/ML API）；`capabilities` 这一条命令
本身在基础依赖上即可运行。实施记录：
[`docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md`](docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md)。

---

## 配置指南

### QC 可执行文件

```yaml
executables:
  gaussian:
    path: "/opt/software/gaussian/g16/g16"
    root: "/opt/software/gaussian/g16"
  orca:
    path: "/opt/software/orca/orca"
    ld_library_path: "/opt/software/orca"
  crest:
    path: "/opt/software/crest/crest"
  xtb:
    path: "/opt/software/xtb/bin/xtb"
```

### 计算资源

```yaml
resources:
  mem: "32GB"
  nproc: 16
  orca_maxcore_safety: 0.65
```

### S3 低级别理论

```yaml
theory:
  s3_low_level:
    optimization:
      engine: orca
      method: B97-3c
      solvent: acetone
      solvent_model: CPCM
      route_minimum: "Opt"
      route_ts: "OptTS"
      frequency:
        enabled_for_ts: true
        imaginary_cutoff_cm1: -50.0
    single_point:
      engine: orca
      method: r2SCAN-3c
      solvent: acetone
      solvent_model: CPCM
```

### S4 高精度理论

```yaml
theory:
  s4_high_precision:
    optimization:
      engine: orca
      method: M062X
      basis: def2-SVP
      aux_basis: def2/J
      solvent: acetone
      solvent_model: CPCM
      route_minimum: Opt
      route_ts: OptTS
      grid: DefGrid3
      scf: TightSCF
      frequency:
        enabled_for_ts: true
        imaginary_cutoff_cm1: -50.0
    single_point:
      engine: orca
      method: wB97M-V
      basis: def2-TZVPP
      aux_basis: def2/J
      solvent: acetone
      solvent_model: CPCM
```

### S1 CENSO-LITE

```yaml
step1:
  protocol: censo_lite
  censo_lite:
    crest:
      gfn_level: 2
      search_mode: imtd_smtd
      energy_window_kcal: 6.0
      solvent: acetone
    ranking:
      engine: orca
      method: B97-3c
      solvent: acetone
    xtb_thermo:
      enabled: true
      gfn_level: 1
      temperature_k: 298.15
    deduplication:
      backend: torsion_signature
      heavy_atom_rmsd_prefilter_A: 0.25
      torsion_bin_deg: 20.0
```

### PEB 扫描

```yaml
step2:
  scan:
    topology_guard_enabled: true
    scan_start_distance: 4.0
    scan_end_distance: 1.5
    scan_steps: 24
    retry_on_boundary_maximum: true
```

### 配置文件位置

- 主配置：`config/defaults.yaml`
- 模板：`config/templates/`

---

## 测试

### 运行测试

```bash
# 运行全部测试
pytest -v tests/

# V4 协议契约测试
pytest tests/test_v4_protocol_contract.py -v

# V4 检查点测试
pytest tests/test_v4_checkpoint.py -v

# V4 阶段计算器测试
pytest tests/test_v4_stage_calculator.py -v

# 测试覆盖率
pytest --cov=rph_core --cov-report=html
```

### 导入风格检查（CI 门控）

```bash
python scripts/ci/check_imports.py rph_core
```

### 注意事项

- `tests/conftest.py` 自动将仓库根目录添加到 `sys.path`，无需可编辑安装即可运行测试
- 集成测试使用 mock 量子化学计算，不需要真实的 ORCA
- V3 测试已归档到 `tests/deprecated_v3/`
- 参见 [AGENTS.md](AGENTS.md) 了解验证命令

---

## 故障排查

### 1. 可选 Gaussian 兼容后端找不到可执行文件

受支持的 V4 S0-S4 流程不再使用 Gaussian；本节仅适用于直接调用保留的兼容接口。

**错误信息**：
```
FileNotFoundError: Gaussian executable not found: /opt/software/gaussian/g16/g16
```

**解决方案**：
- 检查 `config/defaults.yaml` 中的 `executables.gaussian.path` 是否正确
- 确认已安装 Gaussian 并设置环境变量
- 尝试直接运行 `g16 < test.gjf` 测试 Gaussian 是否可用

### 2. 内存不足导致计算崩溃

**错误信息**：
```
Error termination via Lnk1e in /root/g16/g16
```

**解决方案**：
- 降低 `resources.mem` 和 `resources.nproc`
- 降低 `orca_maxcore_safety`
- 减少 `step2.scan` 中的扫描步数

### 3. CENSO-LITE 构象搜索失败

**错误信息**：
```
RuntimeError: S1 manifest has no selected candidate
```

**解决方案**：
- 增加 `step1.censo_lite.crest` 中的 CREST 采样时间或能量窗口
- 检查 ORCA 和 xTB 可执行文件是否正确配置
- 验证输入 CSV 行的产物 SMILES 是否有效

### 4. S3/S4 特定结构优化失败

当 `continue_on_structure_failure` 启用时（默认），流水线会继续处理其余结构。检查清单中的每结构状态：

- 如果 `opt_status` 不是 `complete`，检查 opt 目录中的 ORCA 输出
- 如果 `sp_status` 不是 `complete`，检查单点输出
- 如果 `ts_frequency_valid` 是 `false`，检查频率输出中的虚频模式

### 5. 流水线未正确恢复

删除 `pipeline.state` 和目标阶段清单，然后重新运行：

```bash
rm -f Output/RXN_000001/pipeline.state
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001
```

### 日志文件

V4 将日志写入输出目录中的 `rph_v4.log`：

```bash
tail -f Output/RXN_000001/rph_v4.log
```

### 调试模式

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --log-level DEBUG
```

### 获取帮助

1. 查看 [GitHub Issues](https://github.com/PengYangchao0808/ReactionProfileHunter/issues)
2. 附上完整错误日志和配置文件
3. 提供最小可复现示例

---

## 文档索引

| 文档 | 内容 |
|------|------|
| [`AGENTS.md`](AGENTS.md) | V4 编程指南 — 构建/测试命令、代码规范、约定 |
| [`rph_core/AGENTS.md`](rph_core/AGENTS.md) | 核心包架构与代码地图 |
| [`rph_core/steps/AGENTS.md`](rph_core/steps/AGENTS.md) | 步骤架构与输出契约 |
| [`rph_core/steps/conformer_search/AGENTS.md`](rph_core/steps/conformer_search/AGENTS.md) | CENSO-LITE 构象搜索 |
| [`rph_core/steps/step2_retro/AGENTS.md`](rph_core/steps/step2_retro/AGENTS.md) | PEB 扫描器 |
| [`rph_core/steps/step3_lowlevel/AGENTS.md`](rph_core/steps/step3_lowlevel/AGENTS.md) | S3 低级别 QC |
| [`rph_core/steps/step4_highlevel/AGENTS.md`](rph_core/steps/step4_highlevel/AGENTS.md) | S4 高精度 QC |
| [`rph_core/utils/AGENTS.md`](rph_core/utils/AGENTS.md) | QC/IO/检查点工具参考 |
| [`config/AGENTS.md`](config/AGENTS.md) | 配置结构说明 |
| [`tests/AGENTS.md`](tests/AGENTS.md) | 测试组织与约定 |
| [`scripts/AGENTS.md`](scripts/AGENTS.md) | 脚本与 CI 工具说明 |
| [`rph_benchmark/AGENTS.md`](rph_benchmark/AGENTS.md) | 基准测试套件文档 |
| [`docs/RPH_V4_COMPLETION_MASTER_PLAN.md`](docs/RPH_V4_COMPLETION_MASTER_PLAN.md) | V4 架构主计划 |
| [`docs/WSL_TEST_PLAN_V4.md`](docs/WSL_TEST_PLAN_V4.md) | WSL 测试计划与 T0-T6 关卡 |
| [`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md) | V5 第一阶段大纲：硝酮 [3+2] 全表机理计算与训练 |
| [`docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md) | V5 交换格式、schema 与 CLI 契约 |
| [`docs/V5_STAGE1_IMPLEMENTATION_REPORT.md`](docs/V5_STAGE1_IMPLEMENTATION_REPORT.md) | V5 第一阶段实现报告与 M0 验证 |
| [`docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md`](docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md) | V5 之后的科学研究大纲：WP0–WP10 工作包、H1–H6 假设、M0–M6 阶段门与 Phorbol 前瞻验证 |
| [`docs/RPH_V5_Agentic_Architecture_Spec.md`](docs/RPH_V5_Agentic_Architecture_Spec.md) | 五模块 Agent 架构开发总纲：E/P/C/F/M 边界、六条铁律、三级物理方程 IR、Orchestrator 与 Blackboard |
| [`docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md`](docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md) | RPH-P V5.2 开发方案：极简反应分类、核心竞争图、有效终态数学模型、残差驱动递归计算与 `rph-p/5.2` 契约 |
| [`docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md`](docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md) | RPH-C V5.1 开发方案：CREST/GFN-FF 构象搜索、逆向 SE-GSM 路径搜索、多保真量化与跨级复用、F1–F4 描述符、Benchmark 验收门与 P0/P1/P2 边界 |
| [`docs/CLI_SERVICE_INDEPENDENCE_2026-12-10.md`](docs/CLI_SERVICE_INDEPENDENCE_2026-12-10.md) | CLI / Service 依赖倒置、安装档位与入口裁定（2026-12-10） |
| [`docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md`](docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md) | 三个 Tier-0 内核与 ComputePort 的实施记录（2026-12-10） |

---

## 学术引用

如果您在研究中使用 ReactionProfileHunter，请引用：

```bibtex
@software{reactionprofilehunter2025,
  title = {ReactionProfileHunter: Automated Reaction Mechanism Exploration},
  author = {Peng Yangchao},
  year = {2026},
  url = {https://github.com/PengYangchao0808/ReactionProfileHunter},
  version = {4.0.0}
}
```

### 相关资源

- **理论背景**：
  - Houk 课题组的计算化学方法论
  - Grimme 的 GFN-xTB 方法论文
  - wB97M-V 泛函性能评估

- **工具文档**：
  - [Gaussian 16 用户手册](https://gaussian.com/man/)
  - [ORCA 输入库](https://sites.google.com/site/orcainputlibrary/)
  - [xTB 文档](https://xtb-docs.readthedocs.io/)

---

## 贡献指南

1. **Fork 本仓库**
2. **创建特性分支**：`git checkout -b feature/amazing-feature`
3. **提交更改**：`git commit -m 'Add amazing feature'`
4. **推送到分支**：`git push origin feature/amazing-feature`
5. **提交 Pull Request**

### 代码规范

- 使用 **pathlib.Path** 处理所有路径（禁止使用字符串路径）
- 使用 **logging.getLogger(__name__) 或 LoggerMixin** 进行日志记录（核心代码中禁止 `print`）
- 遵循 **输出目录幂等性**：存在可复用输出时跳过重算
- 所有量子化学调用必须通过 `utils/qc_interface.py`
- 所有外部 QC 任务必须通过 `qc_jobs.py` 和现有的 QC 接口路由
- **仅使用绝对导入** — 禁止多点多级相对导入（例如使用 `from rph_core.utils...` 而非 `from ...utils`）
- 不得在阶段模块中添加 `subprocess.run`
- 任务降级时保留 XYZ、输出日志和失败诊断信息
- S4 任务失败不得删除或替换可用的 S3 输出
- 每个阶段写入版本化清单并可通过 `pipeline.state` 恢复
- 详见 [AGENTS.md](AGENTS.md) 了解完整编码规范

### 测试要求

- 新功能必须包含单元测试
- 所有测试必须通过：`python -m pytest -q`
- 保持测试覆盖率 > 80%

### 文档要求

- 更新相关的 `AGENTS.md` 文件
- 为新功能添加使用示例
- 更新 `rph_core/version.py` 和 README 徽章中的版本号

---

## 许可证

本项目采用 [MIT License](LICENSE) 开源协议。

---

## 联系方式

- **作者**：Peng Yangchao
- **项目主页**：https://github.com/PengYangchao0808/ReactionProfileHunter
- **问题反馈**：https://github.com/PengYangchao0808/ReactionProfileHunter/issues

---

## 致谢

- **Houk 教授**：提供双层级计算策略建议
- **Grimme 课题组**：开发 xTB 和 CREST 工具
- **Gaussian 和 ORCA 开发团队**：提供优秀的量子化学软件
- **社区贡献者**：感谢所有提交 issue 和 PR 的朋友

---

<div align="center">

**如果觉得本项目有帮助，请给我们一个 Star！**

</div>
