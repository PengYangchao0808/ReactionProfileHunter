# ORCA 6.1.1 方法支持核实（V5 §5 的 L1–L4 协议）

> 目的：解除 V5 计划 §5 中 L1/L3 协议的最大不确定性
> 环境：ORCA 6.1.1（`/opt/orca-6.1.1/orca`）、OpenMPI 4.1.8、xTB 6.7.1、CREST 3.0.2
> 方法：每个关键字组合渲染一个最小输入（水，3 原子），实跑单点/频率，检查 ORCA 是否正常终止
> 日期：2026-12-01

---

## 0　结论

**L1、L2、L3、L4 四档协议所需的方法关键字，ORCA 6.1.1 全部支持。** 但有三个写法/协议上的硬约束必须写进 profile：

1. **ωB97X-3c 必须裸写** `! wB97X-3c`（自动使用它自带的 vDZP 基组）。写成 `! wB97X-3c def2-TZVPP` 也能跑，但那已经不是 3c 复合方法了。
2. **revDSD-PBEP86-D4 必须带 `/2021` 后缀，且必须显式给 AuxC 基组**。写 `revDSD-PBEP86-D4`（无后缀）直接 INPUT ERROR；只给 `def2/JK` 会报 “RI-MP2 needs an AuxC basis”。
   > **2026-12-03 更正（实跑）**：ORCA 6.1.1 拒绝 `RI-revDSD-PBEP86-D4/2021`（`UNRECOGNIZED ... KEYWORD(S)`，rc=4）；可用的写法是 `! revDSD-PBEP86-D4/2021 def2-TZVPP def2/J def2-TZVPP/C RIJCOSX`。`RI-` 前缀不是 ORCA 复合方法名的一部分。
3. **ORCA 拿不到 GFN2-xTB 的解析频率。** 即使写 `! XTB2 Freq` 或 `! XTB2 ANFreq`，实际仍走数值 Hessian（40 原子 132 s）。要解析 Hessian 必须绕出 ORCA 调外部 `xtb --hess`（同结构 2.9 s）。详见 §2。

---

## 1　逐项结果

| # | 对应等级 | 输入关键字 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | L2 | `! r2SCAN-3c` | ✅ 正常终止 | V4 已在用，无变化 |
| 2 | L2 / L1 | `! wB97X-3c`（裸） | ✅ 正常终止 | `The wB97X-3c composite method is recognized`；自动选 `vDZP` 基组 |
| 3 | L2 | `! wB97X-3c def2-TZVPP` | ⚠️ 能跑但语义不对 | `Your calculation utilizes the basis: def2-TZVPP` —— 基组被覆盖，不再是 3c 定义 |
| 4 | L1 | `! wB97X-D4 def2-SVP` | ✅ 正常终止 | 用于 L1 几何优化 |
| 5 | L1 | `! revDSD-PBEP86-D4/2021 def2-TZVPP def2/J def2-TZVPP/C RIJCOSX` | ✅ 正常终止 | `FINAL SINGLE POINT ENERGY -76.346144653913`；AuxC 维度 136 |
| 6 | L1 | 同上但用 `def2/JK` | ❌ rc=55 | `ERROR: RI-MP2 needs an AuxC basis but none was defined!` |
| 7 | L1 | `! revDSD-PBEP86-D4 …`（无 `/2021`） | ❌ rc=4 INPUT ERROR | 后缀不可省 |
| 8 | L3 / L4 | `! XTB2 NumFreq` | ✅ 但为**数值** Hessian | 确认 `XTB2` = GFN2-xTB；40 原子 132 s |
| 9 | L3 | `! XTB2 OptTS NumFreq` | ✅ 关键字接受 | 水是最小值，故报“未收敛”属预期；关键字链本身合法 |
| 10 | L3 | `! XTB2 Freq` / `! XTB2 ANFreq` | ⚠️ 仍退化为**数值** Hessian | 输出头 `| Numerical Hessian |`；见 §2 |

水分子单点耗时：`r2SCAN-3c` 1.2 s、`wB97X-3c` 3.1 s、`wB97X-D4/def2-SVP` 1.3 s、`revDSD-PBEP86-D4/2021`（含 RI-MP2）约 1–2 s。**这些数字不能用于估算真实体系成本**，只证明可行性。

---

## 2　GFN2-xTB 的频率：ORCA 只能数值，解析要走外部 xtb

V5 §5 的 L3 写的是「ORCA XTB2 OptTS + NumFreq」。关键字确实可用，但**频率的算法与成本需要单独决定**。

### 2.1　实测对照

| 路径 | 4 原子（平面 NH₃，反转鞍点） | 40 原子（真实底物） | Hessian 类型 | 虚频判定 |
|---|---:|---:|---|---|
| ORCA `! XTB2 NumFreq` | 8.93 s | **132.11 s** | Numerical | ✅ −1260.81 cm⁻¹ |
| ORCA `! XTB2 Freq` / `ANFreq` | — | — | **仍为 Numerical**（输出头 `| Numerical Hessian |`） | — |
| 外部 `xtb --hess` | **0.02 s** | **2.94 s** | **Analytical**（timing 块 `analytical hessian: 2.874 sec`） | ✅ −1260.82 cm⁻¹ |

- 两条路径给的频率一致（−1260.81 vs −1260.82），说明数值方案**准**，只是**慢**。
- 40 原子上差 **约 45 倍**（132 s vs 2.9 s）。
- ORCA 在请求解析 Hessian 时会打印：`WARNING: Analytical Hessian for XTB is limited in the analysis of the data.`，随后仍转入 xtb 的数值 Hessian 块（`step length 0.005` / `estimated wall time`）。即 **ORCA 6.1.1 对外不提供 GFN2 解析频率**。

### 2.2　对 L3 协议的两个选项

| 方案 | 做法 | 优点 | 代价 |
|---|---|---|---|
| **A · 单引擎数值** | `! XTB2 OptTS NumFreq` 一条命令 | 一个引擎、一个输入、溯源简单；`qc_asset.v1` 的 `engine_version` 单一 | 每个驻点 6N 次梯度；40 原子 2.2 min，全表按边累积 |
| **B · 混合解析** | ORCA `! XTB2 OptTS` 得几何 → 外部 `xtb --hess` 取频率 | 快约 45 倍；解析 Hessian 更稳 | 跨引擎交接：原子顺序/电荷/多重度/溶剂必须逐项对齐；manifest 要记两个引擎版本 |

### 2.3　RPH 侧现状（方案 B 的成本很低）

- `rph_core/utils/xtb_runner.py:349` `XtbRunner.hessian()` **已实现**：调 `xtb <xyz> --hess`，支持 `--alpb <solvent>`、`--chrg`、`--uhf`、`--gfn`，并从 `g98.out`（主）或 `vibspectrum`（备）解析频率。
- `rph_core/utils/qc_interface.py:1170` `hessian()` 是它的封装。
- **但两者都是零调用者**（全仓 grep 无 `.hessian(` 调用点）。
- 解析器实测可用：把 40 原子那把 `g98.out` 喂给 `_parse_g98_frequencies`，得到 **114 个频率**（3N−6 = 114 ✓），前 8 个与 xtb 打印值逐位一致，负频为空。

→ 若选方案 B，**不需要写解析代码**，只需要接线（约 30–60 行）+ 一个跨引擎几何/量子数一致性校验。

### 2.4　关键字适用范围：`OptTS` 与 `NumFreq` 是两件事

| 关键字 | 作用 | 在 V5 里用在哪 | 能否省 |
|---|---|---|---|
| `OptTS` | 过渡态优化 | **只在 TS 搜索**（L3 每条边一次） | 不能，TS 必须 |
| `NumFreq` | 数值频率（振动分析） | **不是 TS 专用**；L3 里只在 **TS 端**需要（验一个虚频 + 拿振型） | 极小值端可以省 |

实测（平面 NH₃，4 原子）：

| 关键字 | 墙钟 | 说明 |
|---|---:|---|
| `! XTB2 Opt` | 0.31 s | 极小值优化，无频率 |
| `! XTB2 OptTS` | 0.54 s | TS 优化，起步用 **Almlöf 模型 Hessian**（`Initial Hessian InHess .... Almloef's Model`），不额外花时间 |
| `! XTB2 OptTS NumFreq` | 11.14 s | 末尾追加 xtb 数值 Hessian，占 ~95% 时间 |

40 原子时 `NumFreq` 是 132 s。所以 **L3 的 R/INT/P 参考只用 `XTB2 Opt`**，不加 `NumFreq`；只有 TS 端加。

> 实现细节：ORCA 的 XTB2 通过 `/opt/orca-6.1.1/otool_xtb <xyz> --grad` 取梯度，只接了梯度接口；频率则交给 xtb 内部的数值 Hessian 模块（日志里 `step length 0.005` 那段）。
> 对照：L2/L1 的 DFT 层次，`Freq` 是**所有驻点都要**（极小值验无虚频、TS 验一个虚频），但那是**解析**频率，成本与 `NumFreq` 完全不是一个量级。

### 2.5　能不能用在构象搜索：不能（实测口径）

用 `Output/_smoke_s1` 的真实 S1 产物做分母（precursor 40 原子、**164 个构象**）：

| 用途 | 结构数 | 单次耗时 | 合计（单核累计） | 判定 |
|---|---:|---:|---:|---|
| L3 · 每条边的 TS | ~21 | 132 s | **~46 min** | ✅ 可接受 |
| L3 · 端点参考（若也加频率） | ~42 | 132 s | ~1.5 h | ⚠️ 可省 |
| L4 · 构象热化学（**误用 ORCA NumFreq**） | 164 | 132 s | **~6.0 h / 单个分子** | ❌ 不可接受 |
| L4 · 构象热化学（现有 `xtb --bhess --enso`） | 164 | 12.2 s | **~33 min** | ✅ 现役做法 |

即：**同一个 40 原子分子，构象侧如果走 ORCA NumFreq 要 6 小时，走外部 xtb 只要 33 分钟，差 10.8 倍。** 而且 6 小时这个量级已经超过整条 S1 的 B97-3c 排序成本（7.9 核时，见下），所以不能用。

对照：S1 的成本大头其实不是频率，是 **B97-3c 单点排序** —— 164 × 173.6 s ≈ **7.9 核时**。V5 的 L4 要把主排换成 r²SCAN-3c，实测 40 原子气相单点 **81.4 s（B97-3c）→ 105.3 s（r²SCAN-3c）**，约 **+29%**，量级不变。

→ 结论：V5 §5 的 L4 写法（CREST/GFN2 构象搜索 + r²SCAN-3c SP，热化学走 xTB mRRHO）与这条成本约束**本来就一致**；需要在文档里写死的只有一句：**L4 禁止使用 ORCA 的 XTB2 NumFreq**。

### 2.6　注意

- `xtb --hess` 在**未完全优化的几何**上会打印 `Hessian on incompletely optimized geometry!`。L3 用它做 TS 验收时，应把这个 RMS 梯度警告当作证据链的一部分保留，而不是吞掉。
- 两条路径的溶剂口径必须一致：V5 默认气相，若某档要 ALPB，ORCA 侧与 xtb 侧都要设，否则频率与势垒不同口径。

---

## 3　对 V5 计划的直接影响

| V5 §5 条目 | 原状态 | 核实后 |
|---|---|---|
| L4：r²SCAN-3c SP | V4 已在用 | ✅ 无需改动 |
| L4：B97-3c 保留为副排 | V4 已在用 | ✅ |
| L2：r²SCAN-3c Opt/Freq + ωB97X-3c 同几何能量 | 未核实 | ✅ 可做；**写法：裸 `! wB97X-3c`，不要叠基组** |
| L3：ORCA XTB2 OptTS + NumFreq | 未核实（C 线最大风险项） | ✅ 关键字链合法；但**频率是数值 Hessian**，40 原子 132 s。要解析频率须走外部 `xtb --hess`（§2） |
| L1：ωB97X-D4/def2-SVP 几何 | 未核实 | ✅ |
| L1：RI-revDSD-PBEP86-D4/2021/def2-TZVPP SP | 未核实 | ✅ 但**必须显式 AuxC**（`def2-TZVPP/C`），且后缀 `/2021` 不可省 |

**C 线因此可以下调风险**：原报告把“ORCA 对这几个方法的支持”列为不确定项并建议先花一小时验证——已完成，L1/L3 的 250–350 行不必按“可能白写”计提。

---

## 4　仍需真实验证的部分（本次未覆盖）

1. **OptTS 的真实收敛行为**：水不是 TS，只验证了关键字合法性。真实 TS 猜测下的收敛率需拿 #3 或一个已知反应实测。**已知**：解析/数值两条 Hessian 路径都能正确识别虚频（平面 NH₃ 上 −1260.81 / −1260.82 cm⁻¹）。
2. **ωB97X-3c 的默认色散/gCP 配置**：输出确认复合方法被识别，但未逐项核对 D4 与 gCP 是否按文献定义自动启用。若 L2 要报“ωB97X-3c 能量”，建议在渲染输入时显式固定色散项并在测试里断言。
3. **大体系成本**：本探测全部为 3 原子水。真实体系（30–50 原子）的双杂化 SP 与数值频率成本需按 V5 §5/§8 的要求，用代表体系实测。

---

## 5　复现方式

探测目录 `.v5_probe/`（已清理）。复现时把下面的脚本放在任意目录，依赖 `water.xyz`：

```bash
cat > water.xyz <<'EOF'
3
water
O  0.0000  0.0000  0.1173
H  0.0000  0.7572 -0.4692
H  0.0000 -0.7572 -0.4692
EOF
```

```python
import os, shutil, subprocess
from pathlib import Path
ENV = dict(os.environ)
ENV["LD_LIBRARY_PATH"] = "/opt/orca-6.1.1:" + ENV.get("LD_LIBRARY_PATH", "")
ENV["PATH"] = "/opt/orca-6.1.1:/opt/openmpi-4.1.8/bin:" + ENV.get("PATH", "")
tests = {
 "wB97X-3c": "! wB97X-3c\n%maxcore 1500\n* xyzfile 0 1 water.xyz\n",
 "revDSD":   "! revDSD-PBEP86-D4/2021 def2-TZVPP def2/J def2-TZVPP/C RIJCOSX\n%maxcore 1500\n* xyzfile 0 1 water.xyz\n",
 "xtb2freq": "! XTB2 NumFreq\n%maxcore 1500\n* xyzfile 0 1 water.xyz\n",
}
for name, body in tests.items():
    d = Path(name); shutil.rmtree(d, ignore_errors=True); d.mkdir()
    (d / "water.xyz").write_text(Path("water.xyz").read_text())
    (d / "job.inp").write_text(body)
    # ORCA 6.1.1 把主输出写到 stdout；RPH 侧由 orca_interface.py:1983-1986 重定向到 .out
    r = subprocess.run(["/opt/orca-6.1.1/orca", "job.inp"], cwd=d, env=ENV,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (d / "driver.log").write_text(r.stdout)
    print(name, "rc=", r.returncode, "normal=", "TERMINATED NORMALLY" in r.stdout)
```

> 备注：本机安装的 ORCA 6.1.1 **不自行写 `.out` 文件**，主输出走 stdout。RPH 的 `orca_interface.py:1983-1986` 用 `Popen(..., stdout=out_f)` 自己重定向，所以现役管线不受影响；但手工跑探测时要自己接 stdout。
