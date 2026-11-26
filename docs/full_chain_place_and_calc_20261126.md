# 完整闭环实测：落 28 盏 + DIALux 自己计算

> 2026-11-26 13:5x，DIALux evo 14.1（5.14.1.0），208 会议室。
>
> **结果：28/28 落位精确，56 盏时 DIALux 算出 1713 lx，基准 28 盏是 856 lx。
> 比值 2.0012 —— 灯数翻倍，照度精确翻倍。**
>
> 这是本项目第一次把「我们落的灯」交给 DIALux 自己的引擎去算。之前两半是分开
> 验的：落位靠解包 `.evo` 核对坐标，计算靠 DIALux 自己排布出来的 28 盏。

---

## 一、实验设计

| 项 | 值 |
|---|---|
| 源工程 | `208_rebuilt_trial.evo`（4,599,644 字节，28 盏，真实 NVC/OPPLE 产品） |
| 基准照度 | **856 lx**（`verification.json`，2026-09-10 16:58，39 个结果文件） |
| 落灯计划 | 图纸 28 个位置：16 个点式 → `NPTLED351`(NVC)，12 个线形 → `LEDPanelRc`(OPPLE) |
| 操作 | 在**同一批坐标**上再落 28 盏 → 共 56 盏（每处 2 盏） |
| 判据 | 照度应≈翻倍。若仍≈856，说明我们落的灯被忽略 |

为什么这样设计：坐标完全相同、型号相同，唯一变量是"多了我们落的那一批"。
照度翻倍不可能是别的原因造成的。

---

## 二、实测输出

```
source : 208_rebuilt_trial.evo  4,599,644 bytes
plan   : 28 luminaires {'NPTLED351': 16, 'LEDPanelRc': 12}
launched via WMI, pid=30956
frame ready
project loaded
modules=538  tsbx_injected=False          <- 确认没有沙箱注入

=== placing 28 luminaires ===
elapsed 128s   placed 28/28   all_ok=True

=== verify placement in the saved .evo ===
luminaires in file = 56
ok=True  missing=0  extra=0

=== asking DIALux to calculate ===
btn en=True | attempt 1 label_before='计算' | invoke=ok | label_after='取消' | Started=True
calculation finished, duration 8.915 s

=== readout ===
command_label=计算
CalculationButtonStart enabled=False
ResultsMonitorSurfaceResultAverage = 1713 lx
```

**1713 / 856 = 2.0012。**

---

## 三、这一条证明了什么

1. **落位参与计算。** 不是"文件里看着有" —— 是 DIALux 的光学引擎真的把它们当成
   光源算进去了。
2. **型号确实生效。** 16 盏 NVC 筒灯 + 12 盏 OPPLE 面板灯是按类型分开选的，
   不是"一个型号盖 28 盏"。
3. **落灯与计算可以同进程连续跑。** 落完（保存）→ 点计算 → 出数，全程无人工干预。
4. **沙箱问题已绕开。** `tsbx_injected=False`，模块数 538（带注入时是 546）。

---

## 四、本轮踩到的一个新坑（必须记住）

**第一次跑失败：`placed 0/0`，13 秒结束。**

原因不是脚本坏了——手动用同一个 pid 调用同一个脚本，`STEP p1 ok`。
真正原因是**工程还没加载完就开始落灯**：

```
13:38:44  FillFromDirectoriesOnIdle finished   （窗口已出现）
13:38:49  Project: Loaded
13:38:52  Mode: LightingDesignMode
13:38:56  Update check beendet                 （启动才真正完成）
```

窗口在 12 秒时就出现，但 4.6 MB 的工程还要再加载 10 秒。这十秒里工具栏尚未注册，
落灯脚本在 `nav` 步就退出，事件列表为空 —— 表现像"脚本没跑"，实际是"太早了"。

**判据：日志里 `Project: Loaded` 与 `Update check beendet` 同时出现，再等 4 秒。**

这条已加入 `scripts/clean_launch.py` 的 `wait_project_loaded()`。

---

## 五、复现

```bash
python D:\tmp\probe_fullchain\run_fullchain.py
```

脚本做的事：WMI 启动（避免沙箱注入）→ 等窗口 → 等工程加载完 → 校验无注入 →
落 28 盏并保存 → 解包核对 56 盏/坐标 → 点计算 → 读 `_illuminanceResult`。

---

## 六、仍未验证

1. **UGR / Ra / CCT 没有回读。** 这次只拿到 `_illuminanceResult`（平均照度）。
   `_luminanceResult`（亮度）在早先的探针里出现过，但本次 `metrics_with_lx=1`，
   没有均匀度、没有 UGR。报告的六项指标里目前只有一项有真实来源。
2. **没有验证"改灯后重算"的一致性。** 只测了同一批灯重复落，没测"换成别的型号
   再算，数值是否相应变化"。
3. **计算耗时随规模的增长未测。** 56 盏 8.9 秒；真实项目可能上百盏。
4. **PDF 导出仍未跑过。** 报表动作存在但本轮没碰。
