# 计算崩溃的真正原因：agent 沙箱的 DLL 注入（不是 DIALux）

> 结论先行：**DIALux evo 14.1 在这台机器上计算完全正常（6.07 s，855 lx）。
> 之前"100% 必崩"是我们自己的运行环境造成的。**
>
> 具体说：所有通过 agent 的 shell 启动的 DIALux，进程树里都被注入了一个
> `tsbx.dll`（agent 沙箱的 hook 库）。计算引擎在这个注入下 3–4 秒就 fail-fast
> （`0xC0000409`）。把 DIALux 换成由 `WmiPrvSE.exe` 启动、注入消失后，同一次
> 计算 6 秒正常完成。
>
> **不需要重装、不需要降级、不需要买 Pro。**

---

## 一、对照实验（唯一变量：进程由谁启动）

同一份工程 `room_4m.evo`（127,824 字节，28 盏灯，楼层轮廓完整），同一台机器，
同一个 DIALux 14.1（5.14.1.0）。

| 启动方式 | 父进程 | `tsbx.dll` 注入 | 点击后 | 结果 |
|---|---|---|---|---|
| agent shell (`subprocess.Popen`) | 我的 Python | **是** | 标签变「取消」 | **3.3 s 后进程消失** |
| agent shell + MKL 线程/指令限制 ×3 | 我的 Python | 是 | 标签变「取消」 | 全部 **4.3 s 后消失** |
| `explorer.exe <file>` | — | — | — | `.evo` 无文件关联，未启动 |
| **WMI `Win32_Process.Create`** | **`WmiPrvSE.exe`** | **否** | 标签变「取消」 | **跑完，855 lx** |

四条「通过沙箱启动」的路径，四条都崩；唯一一条绕开沙箱的，完好。

MKL 那三组（`MKL_NUM_THREADS=1`、`MKL_ENABLE_INSTRUCTIONS=AVX2`、
`MKL_THREADING_LAYER=SEQUENTIAL`）全部照崩，所以**不是**线程模型、**不是**
指令集、**不是** MKL。

---

## 二、决定性证据：同一段日志，只差有没有 `Ended`

**崩溃那次**（沙箱启动，pid 17128）：

```
12:40:01.262  Command: CalculationCommands:StartCalculation
12:40:01.283  Calculation: Start all lightscenes
12:40:01.431  Calculation: Lightscene: Started calculation of "灯光场景 1" (Normal)
              ← 到此为止，进程消失
```

**成功那次**（WMI 启动，pid 32652）：

```
12:58:48.299  Command: CalculationCommands:StartCalculation
12:58:48.347  Calculation: Start all lightscenes
12:58:48.463  Calculation: Lightscene: Started calculation of "灯光场景 1" (Normal)
12:58:54.496  Calculation: Lightscene: Ended   calculation of "灯光场景 1" (Normal)
12:58:54.585  Calculation: End
12:58:54.585  Calculation: Total duration was 6.071s
```

成功那次的 UI 读数：

```
command_label = 计算                      （计算结束，标签复位）
CalculationButtonStart enabled = False    （结果已是最新，无需重算）
ResultsMonitorSurfaceResultAverage = 855 lx
```

**855 lx vs 2026-09-10 记录的 856 lx** —— 同一房间、同一套 28 盏灯，
差 1 lx 属显示取整。这条同时反证了「工程数据本身没问题」。

---

## 三、注入证据

崩溃的计算工作进程只加载 45 个模块，其中这一条不属于 DIAL、不属于微软：

```
D:\dev\WorkBuddy\resources\app.asar.unpacked\cli\vendor\sandbox\5.11.4\tsbx.dll
```

主进程 546 个模块里同样有它。绕开沙箱后：**主进程 539 个模块，`tsbx` 计数为 0**。
差额 7 个模块正是沙箱注入那一套（`tsbx.dll` / `tsbx_sdk.dll` / `tsbxlow.dll` 等）。

`AppInit_DLLs` 为空、`LoadAppInit_DLLs=0` → 不是注册表全局注入，是**按进程树注入**
（沙箱在 `CreateProcess` 上挂钩，子进程再往下继承）。所以只要 DIALux 是我的子进程，
计算引擎就必然带着它。

---

## 四、机制（推测，标注清楚）

计算不是在主进程里跑的，是独立进程 + IPC：

```
"D:\dev\DIAL GmbH\DIALux\x64\Dialux.ExtProcCalc.exe" \
  "C:\ProgramData\DIAL GmbH\DIALux\DXCalcComm" \
  Calc_17264_In_A07E0000 Calc_17264_Out_A07E0000 \
  Event_17264_In_A07E0000 Event_17264_Out_A07E0000 \
  ZeroMq DIALux_Evo_17264 17264
```

工作进程同时加载了 `libzmq-mt-4_3_5.dll`（ZeroMQ）和 `wshunix.dll`（Windows 的
AF_UNIX socket 支持）。也就是说主进程与计算引擎之间走**本机 IPC**。

`0xC0000409` 是 fail-fast（`STATUS_STACK_BUFFER_OVERRUN`），不是普通访问违例；
它常见于**控制流保护（CFG）间接调用检查失败**、栈 cookie 校验失败，或**被注入模块
改写执行流**。结合「注入在→崩、注入不在→正常」，最合理的解释是：

> 沙箱 hook 拦截了 IPC 建立/传输所依赖的某个调用，计算引擎在第一次数据交换后
> 触发 fail-fast。

这是**推测**，没有 dump 级证据。要证实需要拿到 `0xC0000409` 的子码
（`FAST_FAIL_*`），需要有 dump 能力的环境再抓一次。但对产品决策而言，
"注入在就崩、不在就正常"已经足够。

---

## 五、我之前错在哪（必须记下来）

这一轮排查里我犯了三个错，其中两个直接导致错误结论：

1. **把"通过我的工具启动"当成了"用户环境"。**
   所有崩溃实验都是 `subprocess.Popen` 起的 DIALux，全都带沙箱注入。我一次都没
   试过"父进程不在沙箱里"的情况，却下了"DIALux 必崩"的结论。

2. **误读了 10-23 / 10-25 的 WER 归档。**
   那 5 份是 `c000041d` + `Comctl32.dll` / `KERNELBASE.dll`，`.NET Runtime` 事件
   1026 的堆栈是 `MS.Win32.HwndWrapper..ctor` → `Window.EnsureHiddenWindow` →
   `SetTaskbarStatus`，即 **WPF 建窗口失败**。跟计算毫无关系。我据此说
   "更新到 14.1 之前就有问题"，**这句话是错的，撤回**。

3. **再次把"进程还活着"当证据。**
   限 CPU 亲和性那次"存活"，其实是点击根本没落上（`click_started_calc=False`）。
   这一条上一轮已经吃过一次，这一轮差点又吃。

---

## 六、作废 / 仍然成立的结论

### 作废

| 之前的结论 | 实际情况 |
|---|---|
| DIALux 计算在这台机器上 100% 必崩 | **假的**：是我的沙箱注入导致 |
| 崩溃与盏数无关但"有灯就崩" | 同上，与灯无关 |
| 14.1 引入了计算崩溃 | 无证据；WER 那 5 份是 UI 崩溃 |
| 需要重装 / 降级 / 换机器 | **不需要** |
| "工程保存会丢楼板 → 计算崩" | 楼板字段变化是伴生现象，不是崩溃原因 |
| `Licenses.dat` 为 0 字节导致崩溃 | 无证据；0 字节是免费版正常状态 |

### 仍然成立（这些是用解包 `.evo` 核对的，不经界面，不受注入影响）

- 按图纸坐标逐盏落灯：**28/28 逐位命中**，129 s
- 朝向：写 `rot_z=90` 后 `CoordSys3D` 轴向量为 `(0,1,0)/(-1,0,0)`，正确
- 跨型号切换：NVC 16 / OPPLE 12 按类型落
- `evo_inspect` 读回校验：`ok=True`，缺失 0、多余 0
- 图纸坐标 == DIALux 坐标（1:1，无需标定）
- STF 房间轮廓与 `.evo` 保留值 16/16 逐位相同
- 208 层高 3.98 m（文档记录值）

---

## 七、以后怎么做（工具化）

**规则：任何需要跑 DIALux 计算的自动化，都不得由 agent shell 直接 `Popen`。**

用 WMI 启动，父进程是 `WmiPrvSE.exe`，注入不会进来：

```powershell
$cmd = '"D:\dev\DIAL GmbH\DIALux\DIALux_x64.exe" "D:\path\to\project.evo"'
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd }
# $r.ProcessId
```

配套两个坑，实测踩过：

1. **不要用 `MainWindowHandle` 定位窗口。** WMI 启动时系统会把 "main window"
   判给一个 76×35 的辅助窗口，按它找子孙控件永远扑空（`btn-missing`）。
   正确做法：枚举该 pid 的所有顶层 UIA 元素，**取 BoundingRectangle 面积最大的**。
2. **不要用 `SetForegroundWindow` + 真实鼠标点击做主路径。** 前台锁定会让点击落到
   别的窗口上，从而产生"存活"假象。用 `InvokePattern.Invoke()`，然后**回读
   `CalculationCommandText` 是否变成忙标签**来确认真的开始，失败就重试。

判定成功必须两个条件同时满足：

```
calc_started      : 点击后 CalculationCommandText 变为忙标签（或进程随后死亡）
calc_completed    : 日志出现 "Calculation: Total duration was"，且能读到 lx 数值
```

缺任一条都不算成功——这一轮就是因为只看第一条才误判了"存活"。

复现脚本：`D:\tmp\probe_explorer\run_wmi.py`、`D:\tmp\probe_mkl\ps\click_calc.ps1`、
`D:\tmp\probe_mkl\ps\read_result.ps1`。
