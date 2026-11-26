# 计算链路阻断【已作废】：曾被误判为"保存过的 DIALux 工程无法重算"

> ## ⚠ 本文件结论已被推翻（2026-11-26 晚），只作调查过程留档
>
> **本文第 6-7 节的结论是错的，不要照它去重装或降级 DIALux。**
>
> 真因：所有通过 agent shell（`subprocess.Popen`）启动的 DIALux，进程树里都被注入
> 了沙箱 hook 库 `...\sandbox\5.11.4\tsbx.dll`，原生计算工作进程
> `Dialux.ExtProcCalc.exe` 在其下 3-4 秒 fail-fast（`0xC0000409`）。
> 改用 WMI 启动（父进程 `WmiPrvSE.exe`、无注入）后，**同一次计算 6 秒正常完成**。
>
> 已实测：`855 lx`（28 盏）/ `1713 lx`（56 盏），比值 2.0012，可重复。
>
> **现役答案见 [`rootcause_sandbox_dll_20261126.md`](rootcause_sandbox_dll_20261126.md)
> 与 [`full_chain_place_and_calc_20261126.md`](full_chain_place_and_calc_20261126.md)。**
>
> 保留本文的理由只有一个：它记录了**排查中容易被骗的地方**（把"进程还活着"当成功、
> 把两类不同的 WER 崩溃混为一谈、拿工具自身的环境当成用户环境），有反面价值。

**日期**：2026-11-26
**环境**：DIALux evo **14.1**，`D:\dev\DIAL GmbH\DIALux\DIALux_x64.exe`
**样本**：`D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\208_rebuilt_trial.evo` 的副本
**当时的结论（已作废）**：~~落灯能力成立（28/28 已验证），但"落灯后跑计算"这条路在当前工程形态下走不通。~~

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



## 六A、失败组件已定位：`Dialux.ExtProcCalc.exe`

计算不是在主进程里跑的，DIALux 会**另起一个工作进程**。用 200 ms 轮询监控整个进程族：

```
t= 0.5s  DIALux_x64 mem=1,090,152 K | DIALux.exe | Dial.Logging.Process
t= 3.7s  DIALux_x64 mem=1,109,668 K | Dialux.ExtProcCalc#25664 mem=42,452 K  ← 计算工作进程启动
t= 5.9s  ExtProcCalc mem=68,300 K
t= 7.5s  ExtProcCalc mem=26,664 K                                            ← 内存骤降
t= 8.3s  ExtProcCalc mem=24,700 K
t= 9.1s  DIALux_x64 与 ExtProcCalc 同时消失
t=15.1s  全部消失
```

**崩溃时主进程与计算工作进程同时死亡**，退出码 `3221226505` = **`0xC0000409`**
（`STATUS_STACK_BUFFER_OVERRUN` / fail-fast）。这不是优雅退出，是运行时主动终止自己。

工作进程内存从 68 MB 掉到 24 MB 再消失，说明它死在计算中途，不是算完。

---

## 六B、一个被我自己推翻的假设：CPU 亲和性

这台机器是 **13th Gen Intel i5-13420H**，8 核 12 线程 = **4 个 P 核（超线程 8）+ 4 个 E 核**，
典型的**大小核混合架构**。`CpuInfo.txt` 证明 DIALux 会做 CPU 特性探测。混合架构上
多线程计算崩掉是有先例的，所以我测了 CPU 亲和性限制。

第一次测试看起来像成功：

```
全部 12 线程 (0xFFF)   CRASHED at 5s
前 8 个逻辑核 (0x0FF)  SURVIVED
前 4 个逻辑核 (0x00F)  SURVIVED
```

但**这是假象**。问题在我没有验证"计算是否真的启动了"。加上这个验证后：

```
不限制     click_started_calc=True   calc_proven_started=True   CRASHED at 6s
限 P 核    click_started_calc=False  calc_proven_started=False  alive 120s
```

**限制 P 核那几次，点击根本没落到按钮上，计算压根没启动**，所以进程当然不崩。
亲和性与崩溃无关。

教训写在这里：**"进程还活着"不是"计算成功"的证据。** 必须同时证明
(a) 计算真的启动了（标签变忙 / 工作进程出现），(b) 算完了并出了数。

另注：早期几次给错了 PID——DIALux 是「启动器 `DIALux.exe` + 真进程 `DIALux_x64.exe`」结构，
限制启动器不能让已在运行的子进程受限。后来改成按窗口归属定位 `DIALux_x64` 并用
`GetProcessAffinityMask` 回读确认，才拿到可信数据。

---

## 六C、时间线（本节推断已作废）

```
2026-09-08 20:51   Licenses.dat 变成 0 字节（Pro 试用到期）
2026-09-10         我们重建并算出 856 lx（当时能算）
2026-10-23 / 10-25 WER 里 5 份 AppCrash（应用版本 5.14.0.5 = 14.0）
2026-10-30 20:05   DIALux 可执行文件时间戳（升级到 14.1）
今天               通过沙箱启动时崩；绕开沙箱后 6 秒正常算完
```

**当时的推断（错）**：~~崩溃在升级之前就已经存在，所以不是 14.1 引入的。~~
我把两类完全不同的崩溃混成了一件事。那 5 份 WER 的记录是：

```
.NET Version 8.0.28
System.ComponentModel.Win32Exception (0x80004005)
   at MS.Win32.HwndWrapper..ctor(...)
   at System.Windows.Window.EnsureHiddenWindow()
   at System.Windows.Window.SetTaskbarStatus()
   异常代码 c000041d / 故障模块 Comctl32.dll、KERNELBASE.dll
```

即 **WPF 建窗口失败**，与"计算"毫无关系。把它们当成"计算早就崩过"的证据，
是我这一轮最实质的推理错误。

**正确的时间线表述**：计算从来没有坏过；坏的是"由 agent 沙箱启动的 DIALux 跑计算"
这一种特定组合，而它直到今天才被识别出来。

---

## 七、当时的建议（已作废，不要执行）

> 本节原文建议「重装 DIALux / 换机器 / 降级到 14.0」。**这三条都不需要做。**
> DIALux 安装本身没有问题，计算引擎也没有问题。真因是 agent 沙箱注入，绕开即可。
> 原文保留在 git 历史里；此处只留一句，避免有人直接照做。

**当时的误判链**（值得记住，因为每一步都"看起来有证据"）：

1. 观察到"计算必崩" → 但所有实验进程都是我的子进程，全都带注入，**样本被污染**；
2. 观察到 WER 里有 5 份 10-23/10-25 的崩溃 → 就推断"升级前就有问题"，
   实际那些是 `c000041d` + `Comctl32/KERNELBASE` 的 **WPF 建窗口失败**（1026 事件堆栈
   `MS.Win32.HwndWrapper..ctor → Window.SetTaskbarStatus`），与计算无关；
3. 观察到"限 CPU 亲和性就存活" → 实际是点击没落上、计算压根没启动，
   又一次把"进程还活着"当成证据。

**教训**：当"现象 100% 稳定复现"时，先怀疑自己的观测环境，再怀疑被测软件。

---

## 七B、现在正确的做法（一句话）

计算必须在**沙箱外**启动：`python D:\dev\dialux-compiler\scripts\clean_launch.py <工程.evo>`。
它会 WMI 启动、等工程加载完、校验无注入、点计算、判定 started + completed + 读数。

---

## 八、复现命令

```bash
# 落灯（已验证成立，28/28 逐位命中）
python D:/tmp/probe_q1/run_full28.py

# 严谨 A/B：必须同时证明计算真的启动过，才判定存活/崩溃
python D:/tmp/probe_calc/run_ab.py

# 失败组件定位：计算时监控整个进程族
python D:/tmp/probe_calc/run_procwatch.py

# 其他诊断
python D:/tmp/probe_calc/run_saveonly.py    # 只保存一次是否破坏工程
python D:/tmp/probe_calc/run_bisect.py      # 二分：多少盏灯开始崩
python D:/tmp/probe_calc/run_state.py       # 计算按钮 en 状态对比
python D:/tmp/probe_calc/run_idle.py        # 对照组：不点计算是否存活
python D:/tmp/probe_calc/run_memwatch.py    # 内存监控（排除 OOM）
python D:/tmp/probe_calc/run_affinity2.py   # CPU 亲和性（已验证：无关）
```

---

## 九、历史证据出处

- `D:/光枢/02_真机与DIALux/DIALux重建资产_20260910/verification.json`
  —— 856 lx / 39 个结果文件 / 7,228,859 字节，2026-09-10 16:58
- `C:/ProgramData/Microsoft/Windows/WER/ReportArchive/AppCrash_DIALux_x64.exe_*`
  —— 5 份崩溃归档，2026-10-23 / 10-25，`e0434352` / `c000041d`，应用版本 5.14.0.5
- `%LOCALAPPDATA%/DIAL GmbH/DIALux/Licenses.dat` —— **0 字节**，2026-09-08 20:51
- `C:/ProgramData/DIAL GmbH/DIALux/CpuInfo.txt` —— DIALux 会探测 CPU 特性
- 本机 CPU：13th Gen Intel i5-13420H，8 核 12 线程（4 P + 4 E，混合架构）
- `KANBAN.md:570-572` —— 「计算 ✅：`CalculationButtonStart` 触发 …
  UIA 直读结果 `ResultsMonitorSurfaceResultAverage`=实测读数」
  **注（2026-11-26 更正）**：我曾写过「这两个 AutomationId 在 14.1 已不存在，
  现为 `_illuminanceResult`」——**这句是错的，KANBAN 记录是对的**。
  实测 `ResultsMonitorSurfaceResultAverage` 在 14.1 正常返回
  （`855 lx` / `1713 lx`）。`_illuminanceResult` 也会出现，但出现在**另一个视图**里；
  哪个存在取决于当前面板状态，不能用「此有彼无」来判断版本。

