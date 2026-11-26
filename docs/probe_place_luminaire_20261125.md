# 真机实证：按图纸坐标逐盏落灯（UIA 数值路线）

**日期**：2026-11-25
**环境**：DIALux evo **14.1**（5.14.1.0），`D:\dev\DIAL GmbH\DIALux\DIALux_x64.exe`
**样本**：`D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\208_rebuilt_trial.evo` 的**副本**（原始文件全程未动）
**探针产物**：`D:\tmp\probe_q1\`（tree_*.tsv / catalog_rows.txt / q5_work.evo / q7_work.evo）

---

## 一、结论先行

**「按图纸坐标逐盏落灯」在免费版上成立，且坐标逐位精确。**

这条路线此前被 KANBAN 判死，依据是 `KANBAN.md:469`：

> `aid_DrawPoint` 反而无数值框（提示「在 CAD 视窗单击/拖放」）→ 像素路线，脆，弃

**该判断错误**。它是在**点击画布之前**读控件，那时属性面板尚未出现。真相是：

- `aid_DrawPoint` 本身确实没有数值框（面板里只有一句文字提示）；
- 但**对象一经创建并选中**，右侧立刻出现完整的可写属性面板；
- 数值回写后保存，坐标**逐位**进入 `.evo`。

与家具 `furniture.ps1` 同一模式：**点击只是"创建手势"，真实坐标靠数值框回写。**

---

## 二、已验证的落灯配方（可照抄）

| # | 动作 | AutomationId / 方式 | 实测结果 |
|---|---|---|---|
| 1 | 进构造模式 | `MenuGotoConstructionMode` → `ExpandCollapsePattern.Expand()` | ok |
| 2 | 进灯具布置工具 | `MenuGotoShowLuminaireArrangementTool` → `InvokePattern.Invoke()` | ok |
| 3 | 打开"本项目已用灯具" | `LuminaireCatalogButton` → `TogglePattern.Toggle()` | Off → On |
| 4 | 取灯具列表 | `CatalogListBox` 下 `ControlType.ListItem` | **5 项** |
| 5 | 选定目标型号 | ListItem → `SelectionItemPattern.Select()` | `isSelected=True` |
| 6 | **收起目录** | 同一 Toggle 再 Toggle 一次 | **必须**，否则面板遮住画布导致点击落空 |
| 7 | 激活落灯工具 | `aid_DrawPoint` → `InvokePattern.Invoke()` | `en=True` |
| 8 | 点击画布 | `_renderHost` 的 `BoundingRectangle` 内取点 + `SetCursorPos` + `mouse_event(0x0002/0x0004)` | 创建 1 个对象 |
| 9 | 应答弹窗 | `InformationBox` → `Yes` | 文案「结果将无效， 是否继续操作？」 |
| 10 | 核对型号 | `ArrangementObjectName` 读值 | `NVC NPTLED351_NVC.IES` |
| 11 | 写坐标 | `PositionVectorControl_X/Y/Z` → `ValuePattern.SetValue()` | readback 与写入一致 |
| 12 | 写朝向 | `RotationVectorControl_X/Y/Z` | 字段存在且 `IsReadOnly=False` |
| 13 | 写发光点高度 | `LightPointHeight_Value` | 字段存在且可写 |
| 14 | 保存 | `Save` → `InvokePattern.Invoke()` | 字节数变化，落盘 |

**第 9 步的弹窗每次落灯都会出现**（新增灯具使既有计算结果失效）。批量落灯要逐盏应答，或先清空计算。

---

## 三、证据（`.evo` 解包核对，不是界面观感）

### 3.1 两盏灯、不同坐标 → 相对位移精确

```
BEFORE 28 盏
AFTER  30 盏
NEW origins:
   (   2.0000,    1.0000, 4.0000)
   (   5.0000,    4.0000, 4.0000)
DELTA got=(3.0000,3.0000) want=(3.0000,3.0000)
```

### 3.2 选定类型后落灯 → 型号随之带过去

```
catalog items 5
target name  NPTLED351_NVC.IES (NPTLED351)
select done  isSelected=True
catalog closed
placed-product name  NVC NPTLED351_NVC.IES      ← 类型正确
set-PositionVectorControl_X ok got=2
set-PositionVectorControl_Y ok got=1
set-PositionVectorControl_Z ok got=4
AFTER 29  (delta 1)
   NEW (2.0000, 1.0000, 4.0000)
```

保存后 `ProjectData.dat` 内的原始记录：

```
CoordSys3D ((2., 1., 4.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.));
```

**原点 (2,1,4) 与写入值逐位相同。**

### 3.3 朝向：写入 90° → 矩阵正确旋转

```
set-rot-z ok want=90 got=90
AFTER 29  (delta 1)
   NEW (3.0000, 2.0000, 4.0000)
       axis-x = 0., 1., 0.
       axis-y = -1., 0., 0.
       axis-z = 0., 0., 1.
```

这是绕 Z 轴 +90° 的标准旋转矩阵（x 轴 → +Y，y 轴 → −X），**数学上完全正确**，不是"看起来转了"。

线形灯具的朝向可以靠它落地。

---

## 四、灯具目录的真实结构（顺带探明）

`CatalogListBox` 每一项 = 一个"本项目已用灯具"条目，**子节点里的纯数字 Text = 该型号在本工程的使用数量**。

208 副本实测：

| # | 条目名 | 使用数量 |
|---|---|---|
| 0 | `NPTLED351_NVC.IES (NPTLED351)` | **16** |
| 1 | `LEDPanelRc-S-Re295-30W-4000-WH-U19 (140063718)` | **12** |
| 2 | `NLED8243DL 12W 55° 2700K 可调式(方形无边) 赫兹酒店筒灯 (70115509)` | 空 |
| 3 | `no data (no data)` | 空 |
| 4 | `no data (no data)` | 空 |

16 + 12 = 28，与图纸（16 点式 + 12 线形）**逐项吻合**。

**这是不解包 `.evo` 就能判定"换没换、落没落"的硬指标**，比坐标比对更能证明落灯生效。

---

## 五、许可门控：菜单全部 en=True

展开 `File → Import` 后实测：

| AutomationId | 名称 | IsEnabled |
|---|---|---|
| `ImportIfc` | IFC文件... | **True** |
| `ImportLuminaire` | 灯具文件 | **True** |
| `ImportStf` | STF 文件 | **True** |
| `ImportDrawing` | 图纸... | **True** |

**注意**：`IsEnabled=True` 只说明菜单可点，**不代表已授权**。付费墙是在点击之后弹的（`ButtonBuyNow` / `ButtonGoToDialuxPro`）。`Licenses.dat` 里 9 项 Pro 功能 2026-09-08 到期，IFC 实际能否用**仍未验证**。

**但这条已经不影响主路线**——数值落灯走的是构造模式，不经过任何 Import 通道。

---

## 六、这对架构的影响

原计划的"STF 几何占位 → 替换配光"整条链**可以放弃**：

- STF 在 evo 上载不动灯具（三处独立记录 + 本轮副本实测零变化）；
- `ExecutePrototypeChange` 是空操作（2026-11-25 实测，型号使用数量零变化）；
- 而数值落灯**一次到位**：选类型 → 落位置 → 存盘，不需要"先占位再替换"。

新的落灯后端（A 路线）不依赖：IFC、Pro 订阅、STF 灯具段、`ExecutePrototypeChange`。

---

## 七、尚未验证（必须如实标注）

1. ~~**旋转是否落盘**~~ → **已验证**（见 3.3，绕 Z 轴 90° 的矩阵正确）。但只验了 `RotationVectorControl_Z`，X/Y 两个轴未单独验。
2. ~~**Z 与安装高度的关系**~~ → **已解开且已用计算间接验证**：原有 28 盏局部 z=0 + 排布原点 z=4 = 吊顶 4 m，与新落灯具 z=4 等价（见第十节）。
   2026-11-26 完整链路实测：在 28 盏之上按同坐标再落 28 盏 → DIALux 算出 **1713 lx**，而 28 盏基准是 **856 lx**，**比值 2.0012**。
   若新落灯具的 z 语义错（例如被当成地面灯），照度不可能精确翻倍。**仍未做**的是 z 偏移对照（落一盏到 z=0 再算），但那属于"验证 DIALux 自身几何"，不影响本结论。
3. ~~**批量稳定性**~~ → **已验证**：16 盏（129 s，16/16）、28 盏（128–129 s，28/28 逐位命中）、跨型号 28 盏（16 NVC + 12 OPPLE）均零失败。
4. **弹窗频次**：每次落灯都弹「结果将无效」，28 盏就是 28 次。实测 28 次逐次应答均正常、无漏答（128 s 完成），但**能否抑制仍未验**（屏闪与耗时都受影响）。
5. **`ArrangementObjectName` 写值**：可读，未试写入（决定能否按图纸编号命名灯具）。
6. **IFC / 非会员灯具**：菜单 en=True 但付费墙未触发过，实际可用性未知。**注**：数值落灯不走任何 Import 通道，所以这条不阻塞主路线。
7. **`evo_inspect` 的网格归属是启发式**：按"局部坐标是否落在网格节点上"判定父子。
   若某个独立灯具恰好落在网格节点上会被误判。208 实测图纸坐标与网格节点不相交，
   故当前无歧义；换项目时该假设需重新确认。
8. **~~落灯后能否算~~** → **已验证（2026-11-26）**：落 28 盏 → 点计算 → 8.915 s 完成 → `ResultsMonitorSurfaceResultAverage = 1713 lx`。
   见 `docs/full_chain_place_and_calc_20261126.md`。**注意**：必须用 `scripts/clean_launch.py` 启动（WMI，父进程 `WmiPrvSE`），
   用 `subprocess.Popen` 启动会被注入沙箱 DLL 导致计算必崩（见 `docs/rootcause_sandbox_dll_20261126.md`）。

---

## 七B、已知的启动前置条件（不满足会导致"看起来脚本坏了"）

| 前置条件 | 判据 | 不满足时的表现 |
|---|---|---|
| DIALux 必须在沙箱外启动 | 进程模块里无 `tsbx.dll` | 计算 3–4 s fail-fast(`0xC0000409`) |
| 必须等工程加载完 | 日志同时出现 `Project: Loaded` 与 `Update check beendet` | 落灯 `placed 0/0`、事件列表为空 |
| 不能用 `MainWindowHandle` 定位窗口 | 取该 pid 面积最大的顶层 UIA 元素 | `btn-missing` / `main-window-not-found` |
| 必须显式给 `-TargetPid`（多实例时） | — | 操作到别的工程上 |

---

## 八、已接进产品代码

| 文件 | 作用 |
|---|---|
| `src/executor/uia/place_luminaire_at.ps1` | UIA 驱动（纯 ASCII，271 行） |
| `src/executor/uia/place_at.py` | `place_luminaires_at()` / `normalize()` / `place_at_succeeded()` |
| `src/executor/evo_inspect.py` | 读回校验：绝对坐标还原 + 与图纸逐位比对 |
| `scripts/real_action.py` | 新动作 `place_luminaire_at` |
| `tests/test_place_at.py` | 25 条契约 |
| `tests/test_evo_inspect.py` | 16 条契约（用合成 .evo，不入库 4.6 MB 真实工程） |

动作契约：

```python
place_luminaires_at([
    {"x": 2.0, "y": 2.0, "z": 4.0, "rot_z": 0,  "prototype": "NPTLED351"},
    {"x": 4.0, "y": 5.0, "z": 4.0, "rot_z": 90, "prototype": "LEDPanelRc"},
], save=True)
```

`prototype` 是 DIALux 灯具目录条目的**名称子串**；清单会按型号分组，减少切类型次数。
`place_at_succeeded()` **拒绝部分成功**——少落一盏就说明实算的不是本方案。

### 真机端到端（产品接口，不是探针脚本）

**28 盏全量（真实图纸坐标）**

```
drawing targets: 28   by prototype: NPTLED351=16, LEDPanelRc=12
BEFORE element ids: 28
RECEIPT: {"ok": true, "requested": 28, "placed": 28, "failed": 0, "save": true}
elapsed 129s
AFTER element ids: 56
总灯具 56  图纸位置数 28
每处应 2 盏 -> 全部正确
图纸之外的位置: 无
结论： PASS
```

**4 盏跨型号（早期验证）**

```
BEFORE 28 luminaires
p1 .. p4 全部 ok（1 盏 OPPLE + 3 盏 NVC，跨型号自动切类型）
save ok
AFTER 32 luminaires (delta 4)
TARGETS matched 4/4
VERDICT: PRODUCT ACTION CONFIRMED
```

朝向核对（解包 `CoordSys3D`）：

```
OPPLE @ (4,5,4) rot_z=90 → axis-x=(0,1,0)  axis-y=(-1,0,0)   ← 正确旋转
NVC   @ (2,2,4) rot_z=0  → axis-x=(1,0,0)  axis-y=(0,1,0)    ← 单位阵
```

### 真机抓出的两个 bug（静态测试抓不到）

1. **`$save` 与 `[switch]$Save` 重名** —— PowerShell 变量名大小写不敏感，
   把 `AutomationElement` 赋给 `SwitchParameter`，保存那步抛类型错。
   表现极具误导性：**落灯四盏全绿、`place-done` ok、回执 ok=true，但工程没落盘，
   解包后 delta=0**。已改名 `$saveBtn`，并加静态断言钉住。
2. **`startswith("p")` 把 `plan` / `place-done` 当成落灯步** ——
   日志出现「落第 lan 盏」「落第 lace-done 盏」。已改用正则 `^p(\d+)$`。

这两条都只有真机能撞，`pytest` 全绿时它们依然存在。**这是"必须跑真机"的直接证据。**

---

## 九、下一步

1. ~~**旋转闭环**~~ → 已完成。
2. ~~**单类型批量（16 盏）**~~ → 已完成，16/16 零失败。
3. ~~**28 盏全量**~~ → 已完成，28/28 逐位命中，129 s。
4. ~~**房间原点标定**~~ → **不需要**（见第十节，前提判断本身是错的）。
5. ~~**落灯后跑一次计算并回读**~~ → **已完成（2026-11-26）**：28 盏→56 盏，1713 lx vs 基准 856 lx，比值 2.0012。
   见 `docs/full_chain_place_and_calc_20261126.md`。剩下的**不是落灯问题**：六项指标里目前只有平均照度能回读。
6. **`ArrangementObjectName` 写入**：若可写，就能按图纸编号命名每盏灯，回溯性更强。
7. **抑制「结果将无效」弹窗**：28 盏弹 28 次，影响耗时与稳定性。
8. **其余五项指标回读**：UGR / Ra / CCT / 均匀度 / LPD 尚未在 UI 上定位到可靠控件。
   这是报告"六项齐全"的前提，见 `docs/full_chain_place_and_calc_20261126.md` 第六节。

---

## 十、房间坐标：我上一轮判断错了，已推翻

**上一轮结论「DIALux 会把房间居中重定位，必须做坐标标定」是错的。**

错因有两条，都在我这边：

1. **grep 用了字面 `8.78`**，而 `.evo` 里实际存的是 `8.7799999999999994`，
   于是「出现 0 次」被我读成「被重定位」。改成按数值解析后，房间顶点一个不少。
2. **把局部坐标当成了绝对坐标。** `.evo` 里落在**网格排布**中的灯具，
   其 `CoordSys3D` 是**相对排布原点**的偏移，不是世界坐标。

### 真相

房间轮廓存在 `StoreyContourRepresentationData`，**与 STF 写入值逐位相同**：

| | STF | `.evo` |
|---|---|---|
| 点数 | 17（末点闭合重复） | 16 |
| P1 | `11.9, 0` | `11.9, 0` |
| P2 | `11.9, 8.78` | `11.9, 8.7799999999999994` |
| P3 | `9.74, 8.78` | `9.7400000000000002, 8.7799999999999994` |
| … | … | … |
| P16 | `8.3, 0` | `8.3, 0` |

**16/16 逐位吻合。没有任何重定位。**

灯具侧也一样。208 的两个网格排布原点都是 `(5.9495, 4.025, 4.0)`：

```
5.9495 + (-5.004) = 0.9455   ← 图纸点式 x = 0.9455 ✓
4.025  + (-3.066) = 0.959    ← 图纸点式 y = 0.959  ✓
4.025  +  3.066   = 7.091    ← 图纸点式 y = 7.091  ✓
```

网格跨度也吻合：4 列跨度 10.008 → 间距 3.336；4 行跨度 6.132 → 间距 2.044，
与图纸完全一致。

### 顺带解开 Z 的语义

原有 28 盏的**局部 z 是 0**，排布原点 z 是 **4**，加完才是吊顶高度。
所以"局部 z=0"不代表灯在地面。新落的独立灯具 z 直接写 4，两者等价。

### 结论

**`图纸坐标 == DIALux 坐标`，1:1，不需要任何标定。**
落灯时把图纸坐标原样写进 `PositionVectorControl_X/Y/Z` 即可。

判据：新落灯具是**独立对象**（不进网格），所以它的 `CoordSys3D` 就是绝对坐标。
结构证据——落 28 盏前后：

```
base          arrangement=2  element=28  fieldpos=28
batch(+16)    arrangement=2  element=44  fieldpos=28   ← 网格定位数据不变
full28(+28)   arrangement=2  element=56  fieldpos=28
```

排布数量与网格定位数据都没变，只有元素数增长 → 新灯没有进网格。

### 读回校验（`src/executor/evo_inspect.py`）

`evo_inspect` 负责把"我以为落对了"变成"文件里确实对"。它做两件事：
叠加排布原点还原绝对坐标；与图纸坐标逐位比对（默认 4 位小数 = 0.1 mm）。

真实 208 验算：

```
图纸灯位 28
文件内灯具 56
房间轮廓 x 0.000..11.900  y 0.000..8.780
ok: True   缺失 []   多余 []
```

**最强的一条互证**：原有 28 盏（网格排布生成）与新落 28 盏（逐点数值落位）
是两种完全独立的构造方式，算出的坐标集 **完全相同**，且都等于图纸坐标。
