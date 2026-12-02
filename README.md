# 面向大语言模型推理的多精度融合 MAC 与二维阵列

**Multi-Precision Fused MAC & 2D Array for LLM Inference** — 基于 Verilog-2001 实现的运行时动态可配置多精度融合乘累加（MAC）核心及参数化二维计算阵列，面向大语言模型推理场景，重点优化 OCP Microscaling（MXFP8 / MXFP4 / MXINT8）与低比特浮点/整数的计算密度、全链路硬件复用以及长点积累加精度。

本仓库包含单核与二维阵列 Verilog-2001 RTL、独立 Python 位级/周期级参考模型、Icarus Verilog 逐拍共仿验证套件、局部对阶与累加位宽数值实验框架，以及面向 SMIC 28 nm 标准单元库的 Synopsys DC 层次化逻辑综合脚本。

---

## 核心特性

- **10 种运行时可配置模式**：统一支持 **FP4 / MXFP4 (E2M1)**、**FP8 / MXFP8 (E4M3FN、E5M2 及双向混乘)**、**INT4 / INT8 / MXINT8 / INT16**、**BF16** 与 **FP16**，无需按格式堆叠独立算子核。
- **单核全链路深度硬件复用（`mac_core`）**：
  - **共享乘法前端**：16 组前端（每前端 `2 × signed9×9 + 2 × signed5×5`），覆盖从每拍 64 路 4-bit 并行乘积到 8 路 16-bit 四部分积重构；
  - **局部对阶与归约**：FP8/FP16 乘前指数折叠 + BF16 乘后折叠（postfold），共享 32 条 4-bit 步进对阶移位器与 2 棵 16→36-bit 平衡归约树（双组 FP4/INT4 采用 Offset-Binary Packing 并行归约，FP16 采用 19/19 limb 拆分复用）；
  - **长点积累加**：`p_acc = 40`（`signed41` 补码尾数 + `signed10` 指数）、`2-bit 真实低位 (G, R) + 1-bit sticky` 直接补码累加通路，双路 45-bit 主加法器在浮点/MX 与整数间复用，支持最高 `L_max = 16,384` 长点积无内部溢出累加与加后 RNE。
- **均衡 11 级流水与持续满吞吐**：单核 `E0 → E11` 固定 11 拍，三段式 ACC（`D = 3`）配合每路 3 组上下文槽实现 `II = 1` 交错供数；低有效异步复位、门控时钟友好。
- **参数化二维阵列子系统（`mac_array`）**：
  - **边缘共享输入转换器**：仅在行/列边界部署 `16 × (ROWS + COLS)` 颗 `mac_input_convert`（`4×4` 较单核独立配置省 75%，`8×8` 省 87.5%）；
  - **A/B 双侧对称透传**：`i_a_raw` / `i_b_raw` 与 16-bit/边的 `i_scale_a` / `i_scale_b` 均原样透传至 `g0` / `g1`，外部可零配置位自由调度三种双组形态——沿 $N$ 维翻倍（`ROWS × 2·COLS`）、沿 $M$ 维翻倍（`2·ROWS × COLS`）或独立双矩阵并行（2 组 `ROWS × COLS`）；
  - **可选三级边界打拍**：`INPUT_PIPE`、`BROADCAST_PIPE`、`READ_PIPE`（默认全为 `1`，入口至 E11 写回 14 拍，按行分拍寄存读出 51-bit ACC 状态）。

---

## 支持格式与峰值吞吐

以单核 16 组物理乘法前端、`D = 3` 合法交错（`II = 1`、`1 MAC = 2 Ops`）为基准：

| 格式模式 | MX 块缩放 | 每拍归约宽度 × 组数 (`K / G`) | 完整乘积 / 拍 | 单核 @ 1.25 GHz | `4×4` 阵列 @ 1.25 GHz | `8×8` 阵列 @ 1.25 GHz |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **FP4 (E2M1) / INT4** | FP4 支持 | `32 / 2` | `64` | `160 GOPS` | `2.56 TOPS` | `10.24 TOPS` |
| **FP8 (E4M3/E5M2) / INT8** | 均支持 | `16 / 2` | `32` | `80 GOPS` | `1.28 TOPS` | `5.12 TOPS` |
| **BF16** | — | `16 / 1` | `16` | `40 GOPS` | `0.64 TOPS` | `2.56 TOPS` |
| **FP16 / INT16** | — | `8 / 1` | `8` | `20 GOPS` | `0.32 TOPS` | `1.28 TOPS` |

> 注：OCP MX 采用 32 元素缩放块与 8-bit E8M0 共享 scale（`0x00…0xFE`），在局部归约后的独立 MX 级通过无损指数加法精确应用；普通 INT4/INT8/INT16 走 45-bit 精确整数累加，MXINT8 计入 `2^-12` 隐含权重并走浮点累加通路。

---

## 架构概览

### 单核 11 级流水（`mac_core`）

```text
  22-bit Bundles (16×A, 16×B) + Mode/MX/Scale/Ctx
                        │
     ┌──────────────────▼──────────────────┐
     │  E0→E1   R_IN → R_MUL               │  16 前端共享乘法 (32× 9×9 + 32× 5×5) & 共享 9-bit 指数加
     │  E1→E2   R_MUL → R_PROD             │  FP16/INT16 低 8 位旁路四部分积重构 & BF16 postfold
     │  E2→E3   R_PROD → R_MAX             │  双组 16 输入非零 MAX 树 (A: u7, B: u4) + 逐槽非零标志
     │  E3→E4   R_MAX → R_ALIGN            │  8×38b + 24×32b 4-bit 步进对阶 / FP4·INT4 Offset-Binary Packing
     │  E4→E6   R_TREE_LO / HI             │  两棵 16→36b 平衡归约树（两拍切分）
     │  E6→E7   R_TREE → R_SUM             │  41-bit 最终合并（FP16 19/19 limb 拼接 / FP4·INT4 偏置消除）
     │  E7→E8   R_SUM → R_MX               │  MX scale 应用 (e_loc + h) + 符号异或前导检测无损规格化
     │  E8→E9   ACC S1 (R_ACC1)            │  3 上下文槽组合读 + 指数比较 + 对阶与尾部摘要 (G, R, S)
     │  E9→E10  ACC S2 (R_ACC2)            │  双路共享 45-bit 补码主加法器（浮点/MX 与整数复用）
     │ E10→E11  ACC S3 → WB                │  规格化 + RNE 舍入 + 并行重规格化指数选择 + 状态写回
     └──────────────────┬──────────────────┘
                        ▼
     3-Slot Context Handshake (o_state0/1 [50:0], o_ctx_free/done, o_pipe_empty)
```

### 参数化二维阵列（`mac_array`）

```text
                       i_b_raw [COLS×256], i_scale_b [COLS×16]
                                        │
                                [INPUT_PIPE (0/1)]
                                        │
                          COLS×16 边缘 mac_input_convert
                                        │
                              [BROADCAST_PIPE (0/1)]
                                        │ (按列广播 352-bit + 16-bit scale_b)
  i_a_raw [ROWS×256]                    ▼
  i_scale_a [ROWS×16] ──► [INPUT_PIPE] ──► ROWS×16 边缘 Conv ──► [BROADCAST_PIPE]
                                                                        │ (按行广播)
                                                                        ▼
                                                     ┌─────────────────────────────┐
                                                     │   ROWS × COLS  mac_core     │
                                                     │   (全局锁步，E0→E11 11 拍)   │
                                                     └──────────────┬──────────────┘
                                                                    ▼
                                                       按行独热读出 MUX (ROWS:1)
                                                                    │
                                                            [READ_PIPE (0/1)]
                                                                    ▼
                                              o_row_state0/1 [COLS×51], o_result_valid
```

---

## SMIC 28 nm 逻辑综合实测

基于 **SMIC 28 nm HKC RVT** 标准单元库（Synopsys DC `V-2023.12-SP3`，`TT 0.9 V 25 °C`，零线载模型，`150 ps` Setup / `50 ps` Hold Uncertainty，ICG 门控覆盖率 `99.72%`）：

### 1. 单核 `mac_core` 综合与扫频

| 综合版本 / 频点 | 目标频率 | 关键路径 | WNS / TNS | 逻辑级数 | Hold / DRC | 总面积 (`µm²`) | FF + ICG | 默认估算功耗 (`mW`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 初版 RTL 基线 | `500 MHz` | `1.558 ns` | `+0.279 / 0` | 52 | `0 / 1` (3 ps trans) | `36,670.8` | `6,743 + 219` | `4.794` |
| 定型冻结 RTL | `500 MHz` | `1.514 ns` | `+0.322 / 0` | 52 | `0 / 1` (3 ps trans) | `34,484.1` | `5,989 + 195` | `4.454` |
| 扫频 `1.000 ns` | `1.00 GHz` | `0.854 ns` | `0.000 / 0` | 34 | `0 / 1` (3 ps trans) | `36,660.0` | `5,981 + 195` | `8.994` |
| **扫频 `0.800 ns`（甜点）** | **`1.25 GHz`** | **`0.638 ns`** | **`0.000 / 0`** | **31** | **`0 / 0`** | **`38,094.6`** | `5,981 + 195` | `11.454` |
| 扫频 `0.700 ns`（极限） | `1.43 GHz` | `0.541 ns` | `0.000 / 0` | 36 | `0 / 4` (fanout≤31) | `40,005.8` | `5,989 + 195` | `13.414` |

- 同条件 500 MHz 下，RTL 微架构优化净减 **754 FF + 24 ICG**（面积 `-5.96%`）；在 **1.25 GHz** 达成 Setup / Hold / DRC 全零违例，面积 **`0.0381 mm²`**（FP4 算力密度 **`4.20 TOPS/mm²`**）；超频压力测试中 5 条核心流水级（`E0→E1`、`E2→E3`、`E7→E8`、`E8→E9`、`E10→E11`）在 `0.520 ~ 0.543 ns` 同步触顶。

### 2. 二维阵列 `mac_array` 层次化综合（@ 1.25 GHz / `0.800 ns`）

采用自底向上层次化流程复用同频点 `mac_core`（`38,094.59 µm²`）与 `mac_input_convert`（`236.75 µm²`，`23 FF + 1 ICG`，0 违例）并启用 `INPUT_PIPE=1, BROADCAST_PIPE=1, READ_PIPE=1`：

| 阵列规模 | 时序与 DRC | 总面积 | 层次占比（核 / 转换器 / 外围） | FF / ICG | FP4 峰值算力 | FP4 算力密度 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`4×4`**（16 核 · 128 转换器） | **0 Setup / 0 Hold / 0 DRC** | **`0.656 mm²`** (`655,678.7 µm²`) | `92.96% / 4.62% / 2.42%` | `104,238 / 3,425` | **`2.56 TOPS`** | **`3.90 TOPS/mm²`** |
| **`8×8`**（64 核 · 256 转换器） | **0 Setup / 0 Hold / 0 DRC** | **`2.532 mm²`** (`2,531,702.0 µm²`) | `96.30% / 2.39% / 1.31%` | `399,830 / 13,087` | **`10.24 TOPS`** | **`4.04 TOPS/mm²`** |

> **口径说明**：上述数据均属 TT 典型角、RVT 单阈值、零线载、无 SAIF/VCD 翻转率标注的逻辑综合数据，不代表 SS 慢角或后端布局布线签核结果。阵列综合表来自 v2 实测归档（对应移除 A 侧内部镜像 MUX 之前的快照；当前最新双侧透传版 `mac_array.v` 减少了 `128×ROWS` 个入口 2:1 MUX、仅增 `24×ROWS` 个 `scale_a` 触发器，对应打包与综合脚本已就绪于 `scripts/dc/mac_array/`）。

---

## 快速开始与验证

### 环境要求

- Python `3.10+`
- Icarus Verilog（`iverilog`、`vvp`），用于 RTL 编译与逐拍共仿

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m mac_experiment version
```

### 运行硬件仿真与数值实验测试

```sh
# 1. Verilog-2001 零告警语法检查（单核与 4×4 / 8×8 阵列）
iverilog -Wall -g2001 -s mac_core -o /tmp/check_core.vvp -f hardware/filelists/new_arch_mac.f
iverilog -Wall -g2001 -s mac_array -o /tmp/check_array4.vvp -f hardware/filelists/mac_array.f
iverilog -Wall -g2001 -s mac_array -P mac_array.ROWS=8 -P mac_array.COLS=8 -o /tmp/check_array8.vvp -f hardware/filelists/mac_array.f

# 2. 运行全部硬件共仿与参考模型测试（含转换器穷举、前向链、单核、阵列及 DC 报告解析）
.venv/bin/python -m pytest -q hardware/verification/tests

# 3. 运行全部测试（硬件验证 + 数值精度实验框架）
.venv/bin/python -m pytest -q

# 4. 运行局部对阶数值实验（smoke 配置）
.venv/bin/python -m mac_experiment local-align-run --config experiments/configs/local_alignment/smoke.yaml --quiet

# 5. 生成服务器端 SMIC 28 nm 层次化 DC 综合自包含快照包
bash scripts/dc/mac_array/pack_bundle.sh
```

### 已覆盖验证范围

- **独立输入转换器**：穷举验证全部 8 种源格式的 65,536 个 16-bit raw 码字（共 `524,288` 组输入）及异步复位/气泡时序；
- **MAC 前向链与单核**：独立 Python 位级/周期参考模型与 Verilog-2001 RTL 逐拍共仿，覆盖全部 10 种合法 `mode/mx` 组合、`D = 3` 三槽交错、异步复位、非法调度断言与 `16,384` 项长点积；
- **二维 MAC 阵列**：覆盖 16 组格式与 FP8 双向混乘、三槽满速交错、沿 $N$ 翻倍 / 沿 $M$ 翻倍 / 双独立矩阵三种外部排布、独立精确数学矩阵乘交叉核对、单点坐标无串扰验证、异步复位、`2×2` 全 8 种流水参数组合及 `8×8` smoke。

---

## 仓库结构

```text
.
├── hardware/
│   ├── rtl/verilog/
│   │   ├── new_arch/          # 冻结单核 Verilog-2001 RTL（15 核心模块 + mac_input_convert）
│   │   └── mac_array/         # 参数化二维 MAC 阵列（mac_array.v）
│   ├── filelists/             # RTL 编译清单（new_arch_convert.f / new_arch_mac.f / mac_array.f）
│   └── verification/
│       ├── reference/new_arch/# 独立 Python 位级/周期参考模型与矩阵乘打包器
│       ├── tb/                # Verilog-2001 共仿 Testbench
│       └── tests/             # pytest 自动化硬件验证与 DC 报告解析测试
├── experiments/
│   ├── src/mac_experiment/    # 局部对阶与累加位宽数值精度实验框架
│   ├── configs/               # 实验配置（local_alignment / accumulation_precision / legacy）
│   ├── tests/                 # 数值实验框架单元测试
│   ├── scripts/               # 批量实验脚本
│   └── rtl_ablation/          # 归约前加 RTL 消融对照实验
├── scripts/dc/mac_array/      # SMIC 28 nm 层次化 DC 综合、打包与结果汇总脚本
├── pyproject.toml             # Python 包与 pytest 配置
└── README.md                  # 项目说明
```

---

## 设计边界

- **职责边界**：`mac_core` / `mac_array` 聚焦内层高频乘累加数据通路，输出止于 51-bit ACC 上下文状态交接（最终低频 FP32/INT32 输出转换、外部供数排布与冲突调度由上层系统承担）。
- **调度前提**：持续 `II = 1` 满吞吐需外部提供合法的 `D = 3` 多上下文轮转调度，并在全部槽释放且流水排空后切换模式。
- **语义与综合口径**：元素输入采用面向推理的有限化映射（NaN→0，±Inf→有限最大值，subnormal 精确保留）；当前综合结果为 TT 典型角、零线载逻辑综合，后端 APR、SS 慢角与带 SAIF 波形功耗留作后续物理实现工作。
