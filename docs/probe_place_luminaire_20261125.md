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
2. **Z 与安装高度的关系**：208 原有 28 盏的 `CoordSys3D` z 均为 `0.000`，而本轮新落的 z = `4.000`。说明两者用的不是同一套表达（原有那批可能靠「安装高度」字段定位）。**新落的 z=4 是否等于"吸顶 4 m"，未用计算验证。**
3. **批量稳定性**：只落过 1~2 盏，没有跑 28 盏连落。
4. **弹窗频次**：每次落灯都弹「结果将无效」，批量时是否每次都弹、能否抑制，未验。
5. **`ArrangementObjectName` 写值**：可读，未试写入（决定能否按图纸编号命名灯具）。
6. **IFC / 非会员灯具**：菜单 en=True 但付费墙未触发过，实际可用性未知。

---

## 八、已接进产品代码

| 文件 | 作用 |
|---|---|
| `src/executor/uia/place_luminaire_at.ps1` | UIA 驱动（纯 ASCII，271 行） |
| `src/executor/uia/place_at.py` | `place_luminaires_at()` / `normalize()` / `place_at_succeeded()` |
| `scripts/real_action.py` | 新动作 `place_luminaire_at` |
| `tests/test_place_at.py` | 25 条契约测试 |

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

## 九、下一步（按性价比排序）

1. ~~**旋转闭环**~~ → 已完成。
2. ~~**单类型批量（16 盏）**~~ → 已完成，16/16 零失败。
3. **28 盏全量**：16 NVC + 12 OPPLE 按图纸坐标一次落完，核对目录使用数量 16→32 / 12→24。
4. **房间原点标定**：见下一节——这是接产品前必须解决的前置问题。
5. **`ArrangementObjectName` 写入**：若可写，就能按图纸编号命名每盏灯。

---

## 十、一个必须解决的前置问题：房间被 DIALux 重定位

实测发现：**STF 里写的房间坐标不会被原样保留。**

`room_4m.stf` 里房间顶点是 `(11.9, 0) (11.9, 8.78) (9.74, 8.78) …`，
但保存后的 `.evo` 里：

| 目标值 | 在 `ProjectData.dat` 出现次数 |
|---|---|
| `11.9` | 6 |
| `8.78` | **0** |
| `9.74` | **0** |
| `2.55` | **0** |
| `8.26` | **0** |

而所有 `CoordSys3D` 的 x/y 范围都是 **±13.97**（以原点为中心）。
说明 DIALux 在导入 STF 时对房间做了**居中重定位**。

对比 208 的灯具与图纸：

| | x | y |
|---|---|---|
| 图纸灯位范围 | 0.945 .. 10.954 | 0.959 .. 7.091 |
| `.evo` 灯位范围 | -5.004 .. 5.004 | -3.066 .. 3.066 |
| 平移量 | **-5.949** | **-4.025** |

x 的平移量 = 房间 bbox 中心 5.95（吻合）；
**y 的平移量 4.025 ≠ bbox 中心 4.39，也 ≠ 多边形质心 4.206**。

所以 DIALux 的居中规则**不是** bbox 中心，也不是质心。
208 这个工程更特殊：它的灯具是 `align_luminaires.py` 按包围盒拟合阵列做的，
**不能用来反推变换**。

### 结论与对策

**不能假设"图纸坐标 = DIALux 坐标"。** 接产品前必须二选一：

- **方案 A（推荐）**：建完房间后，从 `.evo` 或界面**读回房间实际位置**，
  算出平移量再落灯。自校正，对任何形状都成立。
- **方案 B**：先只支持矩形房间，并验证矩形下居中规则是否等于 bbox 中心
  （若是，则 `luminaire_dialux = drawing - drawing_bbox_center` 直接成立）。

**未验证**：矩形房间下 DIALux 是否按 bbox 中心居中。这一条决定方案 B 能否用。
