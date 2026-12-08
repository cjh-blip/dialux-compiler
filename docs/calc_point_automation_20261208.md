# 计算点通道（2026-12-08 真机验证）

> 一句话：**异形桌改用一个计算点测该点照度，真机跑通了——放置、三个坐标数值写入、
> 计算、结果面板独立一行 lx，全部成立；软件对点不给均匀度。**

## 一、为什么改成点（口径决定，2026-12-07 20:45 用户拍板）

原先想给异形桌建「精确轮廓」的计算面，两条路都撞墙：

| 尝试 | 实测结果 |
|---|---|
| 多边形计算面（`aid_NewPolygonalCalculationObject`） | 入口存在，但顶点表 `PolygonPoints` 在绘制中 `enabled=False`，`SetValue` 抛异常、`SetFocus` 报「目标元素无法接收焦点」→ **顶点只读，只能靠画布 3D 点选**，落点不可控（实测一次落在 y=−2.1 m，房间外） |
| L 形按 bbox 建矩形面 | 每块 bbox 1.96 m²、实际 1.39 m² → 每块多盖 0.57 m²（**+41%**），四块合计多盖 2.28 m² |

结论：软件没把「按异形轮廓精确建面」当常规路径，为 1.4 m² 的小面继续较劲不划算。

**新口径：**
- 十字桌 = 4 个计算点（隔板是实体分隔，实地就是 4 个独立工位面），一块一个，z = 0.75
- 只判该点照度 E 是否达标，**不判 U₀**
- 报告必须写明「该桌按计算点评估，未判均匀度」
- 会议桌这类大面继续按计算面判 U₀

## 二、真机证据（2026-12-08 09:10，evo 14.1）

工程：`D:\tmp\guangshu_verify_20261208\points_test.evo`（由 12 面工程复制而来，28 盏）

### 1. 放置 + 坐标可写

| 步 | 读数 |
|---|---|
| 点「置入计算元件」（`aid_NewPointCalculationObject`）后点一次画布 | `ObjectName=计算点 1`、`Positioning=(9.510, 8.050, 0.000)` |
| 写 `Positioning_X/Y/Z = 2.34 / 1.37 / 0.75` | 三个 `SetValue` 全 `ok` |
| 读回 | `X=2.340  Y=1.370  Z=0.750` ✔ |

左侧面板**只有 5 个可写字段**：`ObjectName`、`ObjectDescription`、`Positioning_X/Y/Z`。
**没有 `Rotation_*`** —— 点不需要朝向，比面少一半的坑。

### 2. 结果面板独立一行，且不给均匀度

计算后 `ResultsMonitorList` 共 30 行，末两行：

```
ROW28 ResultGroupName=计算点 1
ROW29 ResultsMonitorPointResult=856 lx | PointUniformityAverage=-
```

- 点的结果元素 id 是 **`ResultsMonitorPointResult`**（面是 `ResultsMonitorSurfaceResultAverage` + `...UniformityAverage`）
- 均匀度字段值是 `-`：**软件自己就不给点算 U₀**，与「点不判均匀度」的口径天然一致

### 3. 点值与面值只差 0.7%（顺带验证「点估够用」）

同一次计算、同一块桌面（`LINEARC_026`，右上 L 模块）：

| 量测方式 | 读数 |
|---|---|
| 该桌计算面（1.4×1.4 矩形） | Ē **850 lx**，U₀ 0.88 |
| 该桌中心计算点 | **856 lx** |

差 **6 lx（0.7%）**。用户的原判断（「别处达标，那里不会特别差；用点估也应该准」）
在这个样本上成立。

## 三、产品化：`calc_points` 通道（2026-12-08 真机 4/4）

### 用法

```bash
python scripts/real_action.py calc_points --params-file params.json
# params.json: {"furniture": [...IR 家具记录...], "workplane_m": 0.75, "save": true}
# 也可直接给 {"points": [{"name": ..., "x": ..., "y": ..., "z": ...}]}
```

- 新模块：`src/executor/uia/calc_point.py`（计划换算 + 代表点 + STEP 解析）
- 新驱动：`src/executor/uia/calc_points.ps1`（ASCII、与 `calc_surfaces.ps1` 同一套 STEP 契约）
- STEP 名：`plan` / `init` / `nav` / `p<N>` / `p<N>-retry` / `save` / `point-done`

### 代表点怎么取

不能取 bbox 中心：L 形凹角处会落在多边形外（点就量到空气了）。`interior_point()`：
先取面积重心，重心在多边形内就用；否则在 bbox 撒 24×24 网格，取**离边界最远**的内部点。

### 真机结果（208 十字桌 4 块模块）

| 模块 | 代表点 (m) | 点照度 | 对应矩形面（昨天） |
|---|---|---|---|
| `LINEARC_029_E15_3F18` | (2.202, 2.632) | **931 lx** | — |
| `LINEARC_031_E15_3F18` | (2.202, 1.508) | **858 lx** | 850 lx / U₀ 0.88 |
| `LINEARC_033_E15_3F17` | (1.078, 2.632) | **814 lx** | — |
| `LINEARC_054_E15_3FF3` | (1.078, 1.508) | **747 lx** | — |

- 回执：`created=4/4`、`judged=illuminance_at_point`、`uniformity=false`
- 4 个代表点全部落在各自 L 形内部（离线核过 `point_in_polygon`）
- 点 858 lx vs 面 850 lx：**差 1%**，面上还盖着 0.57 m² 空气

### 已知限制

- **不是幂等的**：重复跑会在同一位置再叠一个同名点。重复执行前要先确认工程里有没有。
- 通道超时预算 60 s + 20 s/点（实测约 7 s/点）。

## 四、还没做的

1. 壳侧命令 `dialux.real.calc_points`（`standalone/app_real.py`）——**下一步**
2. 平台口径：哪些家具走点、哪些走面（小面走点，会议桌走面），理由要能读
3. `report.py` 目前只认面结果（`ResultsMonitorSurfaceResultAverage`），点的
   `ResultsMonitorPointResult` 进报告未接
4. 点的结果没有 U₀ —— 报告模板要允许「只报 E」的行，不能留空字段装成算过

## 五、复现

```powershell
# 起工程（WMI，继承 WinDesk 才能操作 UIA）
powershell -File D:\tmp\spawn3.ps1 -Cmd "powershell -File D:\tmp\open_evo.ps1"

# 摆正窗口（WMI 起的实例窗口只有 160x28）
powershell -File D:\tmp\spawn3.ps1 -Cmd "powershell -File D:\tmp\prep_window.ps1 -TargetPid <pid>"

# 放点 + 写坐标
powershell -File D:\tmp\spawn3.ps1 -Cmd "powershell -File D:\tmp\probe_calc_point.ps1 -TargetPid <pid> -X 2.34 -Y 1.37 -Z 0.75 -OutPath <out>"

# 存盘 + 计算 + 读结果
powershell -File D:\tmp\spawn3.ps1 -Cmd "powershell -File D:\tmp\calc_and_read.ps1 -TargetPid <pid> -Save -OutPath <out>"
```
