# 计算链路阻断：保存过的 DIALux 工程无法重算

**日期**：2026-11-26
**环境**：DIALux evo **14.1**，`D:\dev\DIAL GmbH\DIALux\DIALux_x64.exe`
**样本**：`D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\208_rebuilt_trial.evo` 的副本
**结论**：**落灯能力成立（28/28 已验证），但"落灯后跑计算"这条路在当前工程形态下走不通。**

---

## 一、现象

在落好 28 盏灯的工程上点 DIALux 的计算按钮：

```
t0    label='计算'        按钮 en=True
t2    点下后 label='取消'   ← 计算真的开始了
t6    窗口消失，进程退出
```

不是"计算完成"，是**进程消失**。用对照组排除环境因素：

| 条件 | 结果 |
|---|---|
| 打开工程、不点计算、等 95 s | **存活** |
| 打开工程、点计算 | **6~8 s 内退出** |

所以问题在计算本身，不在运行环境。

---

## 二、二分定位

| 工程 | 灯具数 | 点击结果 |
|---|---|---|
| 原始 208 | 28 | **`CLICK fail`（按钮 en=False）**，进程存活 |
| +4 盏 | 32 | `CLICK ok` → **7 s 崩** |
| +16 盏 | 44 | `CLICK ok` → 6 s 崩 |
| +28 盏 | 56 | `CLICK ok` → 8 s 崩 |

**只要有一盏新落的灯，计算就崩；与盏数无关。**

---

## 三、一个伴生现象：保存动作本身会破坏工程

> **注**：本节现象真实存在，但**不是崩溃原因**（见第六节：干净工程同样崩）。
> 保留记录是因为它会影响交付物的完整性校验——保存一次，楼板和 Results 就变了。

### 3.1 只打开 + 点一次保存（一盏灯不动）

```
BEFORE  floor=1  4,599,644 字节  objs=2222
AFTER   floor=0  4,683,617 字节  objs=2223
```

`FloorSlabRepresentationData`（楼板）**归零**。文件反而变大了 84 KB（新增了别的东西），但楼板没了。

### 3.2 Results 目录整体缩水

| 工程 | Results 条目数 | Results 总字节 |
|---|---|---|
| 原始 208 | 43 | **7,228,859** |
| full28（保存过） | 17 | **2,941,111** |

原始工程带着完整的计算结果，**保存一次就丢掉 59%**。

### 3.3 计算按钮的 en 状态直接对应这个差异

| 工程 | `btn_en` | 楼板 | Results |
|---|---|---|---|
| 原始 208 | **False** | 1 | 完整 7.2 MB |
| 只保存一次 | **False** | **0** | 缩水 |
| +4 盏 | **True** | 0 | 缩水 |
| +28 盏 | **True** | 0 | 缩水 |

原始工程按钮 disabled 是因为**它已经有结果，不需要重算**。
保存后结果残缺 → 按钮变 enabled → 点下去 DIALux 试图补齐结构 → **崩**。

### 3.4 `_illuminanceResult` 也不稳定

同一个文件，不同时刻读数不同：第一次读到 `769 lx` 和 `940 lx`，后来一律 `missing`。
说明这个控件依赖运行时的结果上下文，工程里保存的 Results 残缺时它就消失。

---

## 四、这意味着什么

**不能在有计算结果的工程上落灯再重算。** 那条路必然崩。

正确的工序应该是：

```
干净建壳（无结果） → 落灯 → 计算 → 回读 → 保存
```

而不是：

```
打开带结果的成品 → 落灯 → 保存 → 重算   ← 崩在这
```

我们之前一直在第二种上做，因为 208 成品工程是唯一有真实房间和灯具的样本。

---

## 五、已验证成立的部分（不受此阻断影响）

| 能力 | 状态 |
|---|---|
| 按图纸坐标逐盏落灯 | ✅ 28/28 逐位命中，129 s |
| 朝向 | ✅ 写 90° 后矩阵正确 |
| 跨型号切换 | ✅ NVC 16 / OPPLE 12 自动切换 |
| 读回校验 | ✅ `evo_inspect` 的 `ok: True`，缺失 0、多余 0 |
| 原有 28 盏（网格）与新 28 盏（逐点）坐标集 | ✅ **完全相同** |

落灯这条路是通的。卡住的是它下游的计算。

---

## 六、进一步定位：不是"保存过的工程"，而是"从没算过"

### 6.1 干净的 STF 工程同样崩

`room_4m.evo`（2026-09-10 16:33 由 STF 生成，纯房间 + 28 盏，楼板完好，`results=70` 字节）：

```
BEFORE: bytes=127824 lum=28 floor=1 space=1 results=70
state:  btn_en=True label=计算
click -> INVOKE ok
RESULT: DIED at 6s         ← 同样崩
```

**楼板完好、Results 干净，一样崩。** 所以前两节说的"楼板丢失""Results 缩水"都不是崩溃原因。

### 6.2 原始 208 之所以点不动，是因为它已经算过

`verification.json`（2026-09-10 16:58）记录：

```json
"result_files": 39,
"result_bytes": 7228859,
"ui_results_rounded": { "mean_lx": 856, "min_lx": 329, "max_lx": 1079 }
```

`208_rebuilt_trial.evo` 当年**成功算出 856 lx**，带着完整结果。
所以打开它时计算按钮 `en=False`——不需要重算。

### 6.3 真正的共同点

| 工程 | 有无历史结果 | 点计算 |
|---|---|---|
| 原始 208 | 有（39 个文件 / 7.2 MB） | 按钮 disabled，点不动 |
| 保存过的 208 | 残缺 | enabled → **崩** |
| room_4m（STF 干净） | 无（70 字节） | enabled → **崩** |

**凡是"没有完整历史结果"的工程，一点计算就崩。**

而 2026-09-10 那次是能算的（856 lx 是真的）。

### 6.4 崩溃的直接证据：.NET 未处理异常

崩溃不是内存耗尽——**内存全程平稳，进程瞬间消失**：

```
t=0s  mem=1,095,040 K
t=1s  mem=1,095,576 K
t=2s  mem=1,095,616 K
t=3s  PROCESS GONE
```

Windows 错误报告里早有 DIALux 崩溃归档：

```
10/25/2026 03:16:08  AppCrash_DIALux_x64.exe
10/25/2026 03:15:40  AppCrash_DIALux_x64.exe
10/23/2026 09:18:47  AppCrash_DIALux_x64.exe
10/23/2026 09:18:20  AppCrash_DIALux_x64.exe
10/23/2026 09:07:13  AppCrash_DIALux_x64.exe
```

`Report.wer` 关键字段：

```
应用程序版本   5.14.0.5      ← 14.0，不是 14.1
故障模块       KERNELBASE.dll
异常代码       e0434352      ← .NET CLR 未处理异常
异常代码       c000041d      ← STATUS_FATAL_USER_CALLBACK_EXCEPTION
```

**`e0434352` = .NET 未捕获异常。** DIALux 的托管代码抛异常没接住，进程直接被终止。
`c000041d` 是 WPF 事件回调里抛异常时的常见码。

### 6.5 结论修正

我原先猜"14.1 引入的缺陷"**不成立**——WER 记录显示 **14.0（5.14.0.5）时期就在崩**。

真正成立的结论只有一条：

> **这台机器上的 DIALux，只要真正跑一次计算就会因 .NET 未处理异常退出。**
> 与我们的落灯代码、工程内容、内存都无关。

### 6.6 为什么 2026-09-10 能算出 856 lx

那时的环境与现在不同（DIALux 版本、系统补丁）。现在的崩溃是**环境侧退化**，
不是工程文件的问题——同一个 `208_rebuilt_trial.evo` 当时算得出，现在算不出。

---



## 七、下一步（需要决策）

现在已知这是 **DIALux 侧的 .NET 崩溃**，我们能做的是换环境或换版本，不是改代码。
按成本递增：

1. **重装 DIALux**（最便宜，先试）
   - 现有安装里 `Licenses.dat` 是 **0 字节**（2026-09-08 20:51，正好 Pro 试用到期那天）
   - 登录状态正常（账号在、缓存今天刚更新），所以不是登录问题
   - 但"许可文件被清空"与"计算必崩"同时出现在 09-08 之后，值得先排除安装损坏

2. **降级到能算的版本**
   - 2026-09-10 算出过 856 lx
   - 风险：UIA 控件 id 要重验（14.1 已经把
     `ResultsMonitorSurfaceResultAverage` 换成了 `_illuminanceResult`）

3. **换一台机器测**
   - 确认是"这台机器"还是"这个版本"
   - 换机器能算 → 本机安装/系统问题；也崩 → 版本问题

**不建议**：继续在"落灯后重算"上投入。无论工程怎么造（干净 STF、带结果、带/不带楼板），
只要真正跑计算就崩。

**需要 cjh 决策**：先重装 DIALux，还是先换机器验证？

---

## 八、复现命令

```bash
python D:/tmp/probe_q1/run_full28.py        # 落灯（已验证成立，28/28）
python D:/tmp/probe_calc/run_saveonly.py    # 只保存一次是否破坏工程
python D:/tmp/probe_calc/run_bisect.py      # 二分：多少盏灯开始崩
python D:/tmp/probe_calc/run_state.py       # 计算按钮 en 状态对比
python D:/tmp/probe_calc/run_clean_calc.py  # 干净 STF 工程点计算
python D:/tmp/probe_calc/run_idle.py        # 对照组：不点计算是否存活
python D:/tmp/probe_calc/run_realclick.py   # 真实鼠标点击（排除 UIA Invoke 因素）
python D:/tmp/probe_calc/run_memwatch.py    # 计算期间内存监控（排除 OOM）
```

---

## 九、历史证据出处

- `D:/光枢/02_真机与DIALux/DIALux重建资产_20260910/verification.json`
  —— 856 lx / 39 个结果文件 / 7,228,859 字节，2026-09-10 16:58
- `C:/ProgramData/Microsoft/Windows/WER/ReportArchive/AppCrash_DIALux_x64.exe_*`
  —— 5 份崩溃归档，2026-10-23 / 10-25，`e0434352` / `c000041d`
- `%LOCALAPPDATA%/DIAL GmbH/DIALux/Licenses.dat` —— **0 字节**，2026-09-08 20:51
- `KANBAN.md:570-572` —— 「计算 ✅：`CalculationButtonStart` 触发 …
  UIA 直读结果 `ResultsMonitorSurfaceResultAverage`=实测读数」
  **注**：这两个 AutomationId 在 **14.1 已不存在**，现为 `_illuminanceResult` /
  `_luminanceResult`。
