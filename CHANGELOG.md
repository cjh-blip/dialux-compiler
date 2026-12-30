# 变更记录

> 版本号以 `CHANGELOG.md` 顶部为准；只有合入 `main` 时才对外发版。
> 口径：PATCH 只修 bug，MINOR 加能力（旧产物照读），MAJOR 断兼容。

## v0.13.3 — 2026-12-30

### 修复

- **DXF 解析防误判加固（`src/parser/dxf.py`）**：
  - 将 `ParseConfig.room_layers` 恢复为 `["ROOM", "SPACE", "房间", "0"]`，改为仅在主路径无房间候选时才回退扫描 `WALL`/`墙` 闭合轮廓（过滤细长剪力墙条与柱子），避免建筑 DXF 误生假房间/假家具；
  - 默认 `LIGHT`/`LUMINAIRE`/`LAMP`/`灯具` 图层矩形灯具识别升级为 `Shapely minimum_rotated_rectangle` 矩形度校验（`>= 0.92`）与真实旋转边长测量，覆盖 `LWPOLYLINE`/`POLYLINE` 与 `1200×200 mm` 条形灯，拒绝 L 形/三角形/折线并修正 45° 旋转条形灯分类。
- **家具 UIA 工具守卫、平面视图切换与批量熔断诚实性（`src/executor/uia/furniture.ps1`、`furniture.py`）**：
  - `$toolReady` 改为检查 `FurnitureCatalog` / `CuboidWidth`，不再被灯具工具共用的 `aid_DrawPoint` 误判；
  - `buttonFloorPlan` 改用 `TogglePattern`（仅在无 `TogglePattern` 且控件可用时才回退 `ClickEl`）并回报切换后状态；
  - `RotationVectorControl_X/Y` 归零增加 fast-path（已为 0 时跳过焦点踢出，非 0 归零失败输出 `furniture-rot-warn`）；
  - `place_furniture_batch` 增加连续失败熔断（`max_consecutive_failures=3`，兼容 `None`），熔断/取消时诚实返回 `saved=False`、`save_requested` 与 `cancelled`。
- **计算完成后自动保存保护（`src/executor/uia/calc.ps1`、`calc.py`、`scripts/real_action.py`）**：
  - 默认开启 `-SaveAfter`，保存后轮询 `#32770` 另存为弹窗并按 `Esc` 干净关闭（避免未保存工程卡死），调用异常/弹窗跳过时发射 `STEP calc-save warn`（`calc.py` 保留 warn 信息但不阻断 `calc-done`）。

## v0.13.2 — 2026-12-15

### 修复

- **3D 家具质心偏移原点、写入顺序与 Cuboid 旋转角隔离（`src/executor/uia/furniture.py`、`src/executor/uia/furniture.ps1`、`tests/test_furniture_3tier_uia.py`）**：
  - `build_furniture_command()` 在 Tier B 优先透传质心偏移补偿原点 `placement_pos_m`；Cuboid 回退保持使用 `center_m` 且仅消费原始 `rotation`（不继承 Tier B 目录匹配旋转角）；
  - `furniture.ps1` `Place-ActiveObject` 改为按 `SizeVectorControl` → `RotationVectorControl_Z` → `PositionVectorControl` 顺序写入，避免偏心原型缩放/旋转后位置发生 UI 漂移；
  - 增补 `build_furniture_command` 原点/旋转隔离及写入顺序单测。

## v0.13.1 — 2026-12-15

### 修复

- **3D 家具写入后复读误判全部失败与首次切换误关浮窗（`src/executor/uia/furniture.ps1`、`scripts/real_action.py`、`tests/test_furniture_3tier_uia.py`）**：
  - 修复 `CleanNumStr` 在 PowerShell 5.1 中调用 `.Replace([char]0x00B0, '')` 触发 `Cannot convert value "" to type "System.Char"` 异常，导致 `SameNum` 退化为纯字符串比对（`Fmt` 输出 `"1.4"` vs DIALux 返回 `"1.400"`）从而误判 `position-set-unconfirmed` / `cuboid-dimension-set-failed` 的根因；
  - 修复 Cuboid 回退与 `import_3ds` 分支在对象浮窗已展开时盲目点击 `FurnitureCatalog` 反向关掉浮窗（导致首件报 `cuboid-dimension-control-missing`）的问题，并在 Cuboid 选择后增加 `EscOnce` 兜底复查；
  - `Set-FieldWithKick` 增加最近失败字段诊断（字段名、期望值、实读值），`real_action.py::_ch_place_furniture()` 在多级降级全败时附带完整 `tier_trace` 轨迹；
  - 新增真实 `powershell.exe -NoProfile` 解析与 `Fmt`/`CleanNumStr`/`SameNum` 9 组回归测试。

## v0.13.0 — 2026-12-15

### 修复

- **打包模式 70% 假超时修复（`scripts/clean_launch.py`、`tests/test_clean_launch_log_discovery.py`）**：
  - 修复独立打包版改写 `USERPROFILE`/`HOME` 为 `AppData\Local\Guangshu` 后，`Path.home()` 找不到 WMI 启动的 DIALux 在真实用户目录生成的 `DIALux_Logfile_<pid>.log` 导致 180s 假超时的问题；
  - 新增 `candidate_log_dirs()` / `find_dialux_log()` / `read_log_text()`，按 `GUANGSHU_REAL_USERPROFILE` → `HOMEDRIVE`+`HOMEPATH` → Windows 原生用户目录 API（`GetUserProfileDirectoryW` / `SHGetFolderPathW`）→ `LOCALAPPDATA` 上级 → `Path.home()` 顺序查找，并兼容 UTF-8 BOM、UTF-16 BOM 与 ANSI/GBK 日志解码。

### 新增与兼容增强

- **3D 家具 UIA 三级降级通道：B 内置库优先 → A `.3ds` 导入 → Cuboid 兜底（`src/executor/uia/furniture.ps1`、`src/executor/uia/furniture.py`、`scripts/real_action.py`、`tests/test_furniture_3tier_uia.py`）**：
  - `furniture.ps1` 保持严格纯 ASCII（`0` 非 ASCII 字节，PS 5.1 语法 0 错），用 Unicode 码点与 UTF-8 Base64 构造中文控件标签与参数；实装实测 B 链（`FurnitureCatalog` → `更多物件` → 分类 `_lbl` → `PART_TextBox` → `_listSelection` → `套用` → `aid_DrawPoint` → 坐标/旋转/尺寸写入 + `Set-FieldWithKick` 焦点踢出复读校验）与 A 链（`FurnitureImport` / 目录 `导入` → Win11 `#32770` 文件对话框 → 异常清窗），保留 `-TargetPid` 最大顶层窗定位与 `-NoSave` 末件保存；
  - `furniture.py` 与 `real_action.py::_ch_place_furniture()` 支持 `3tier-v1` 方案透传与运行时 `B → A → Cuboid` 自动降级（兼容旧版纯 IR 记录），按件回传 `requested_tier` / `hit_tier` / `tier_trace` 与批量 `by_tier` 汇总；
  - 实测 `pytest tests/ -q` `583 passed, 3 skipped`，`ruff check .` 0 errors（2026-12-15）。

## v0.12.0 — 2026-12-15

### 新增与兼容增强

- **家具驱动兼容 WMI 主窗定位与批量延迟保存（`src/executor/uia/furniture.ps1`、`furniture.py`、`scripts/real_action.py`）**：
  - `furniture.ps1` 新增 `-TargetPid` 与 `-NoSave` 参数，对齐 `luminaire.ps1` 的最大顶层元素主窗定位策略（兼容 WMI 启动后 `MainWindowHandle=0` 的场景），并支持批量摆放家具时仅末件保存工程；
  - `place_furniture()` 与 `_ch_place_furniture()` 透传 `target_pid` 与 `save`，并增补 ASCII 纯净性与参数转发单测。

## v0.11.1 — 2026-12-15

### 修复

- **打包版 `win32gui` 缺失防护**：`src/executor/uia/driver.py::cancel_file_dialogs()` 改用 `try/except ImportError` 降级跳过（与 `blocking_dialogs()` 同口径），修复独立 exe 环境缺 `pywin32` 时真机换型/导入 0.3 秒崩溃的问题。
- **空白启动 DIALux 通道**：`scripts/clean_launch.py` 与 `scripts/real_action.py::_ch_launch_dialux()` 支持空 `evo` 参数启动空白 DIALux 主页（等待 `Update check beendet`），并在 `clean_launch.py` 子进程调用补齐 `CREATE_NO_WINDOW`。

与 `optiflow-app v0.11.0`、`optiflow v0.11.0` 同批完成两轮真机闭环验收。

### 新增与真机打通

- **D1 批量换型在 DIALux evo 14.1 真机跑通**：STF 导入 28 盏占位灯 + `replace_luminaires` 按型号批量替换实测通过（`LuminaireElement = 28`、`LuminairePrototype = 2`，坐标 28/28 匹配）。
- **DIALux 14.1 原生另存为 PDF 通道**：新增 `report_saveas.ps1` 与 `export_report_saveas`（`mode="auto"` 优先矢量另存、非取消失败降级打印），收编 `target_pid` 透传；真机导出 51 页原生 PDF `7,487,470 B`。
- **IR 扩展（Task 2.4）与只读排障**：IR 扩展门窗/分区挂高 `Z`/反射比与 STF 导出；新增 `dump_dialux_tree.ps1` 定位真机 UIA 控件树。

### 修复

- **原生保存框与计算工具导航**：`calc_surfaces.ps1` / `calc_points.ps1` 新增 `EnsureCalcObjectTool()`（换型后通过 Construction 菜单进入计算对象工具）；`report_saveas.ps1` 补齐 `modebar-scan` 兜底切入报表页，并用 `[IntPtr]` 封送 `WM_GETTEXT` / `EM_SETSEL` / `EM_REPLACESEL` 修复 Win11 `IFileSaveDialog` 跨进程路径填写。
- **占位符源匹配与换型链路**：修正 `real_action` 透传 `source_ordinal` / `source_count` / `assume_selected` 参数；兼容 DIALux 14.1 中文占位名「请替换」按占位符序号匹配；单占位符兜底；导入向导后按 `CatalogListBox` 实际打开结果重试；开启点灯位选择探测失败不阻断。
- **14.1 弹窗与死 PID 兜底**：`export_report` 覆盖确认框兼容 `Pane` 后代点击与 `BM_CLICK` 兜底；`Close-Popups` 处理 WPF 提示框；`target_pid` 失效或 WMI `MainWindowHandle=0` 时按进程名重找窗口（覆盖 `calc` / `report` / `calc_surfaces`）。
- **门禁与文档**：`KANBAN.md`、`README.md` 与全量基线更新；实测 `pytest tests/ -q` `568 passed / 3 skipped`，`ruff check .` 0 errors（2026-12-14）。

## v0.6.6 — 2026-12-09

光枢驱动层里程碑：真机四步端到端首次全绿（`Ē = 516 lx`）。

### 修复

- **四个核心驱动缺陷**：取面积最大顶层窗（避开 76×35 隐形辅助窗）、打印列表改 `accSelect` 选中、保存点击改 `SendMessageTimeout(ABORTIFHUNG)` 并兜底替换确认框、删掉报表模式栏写死 `Top>130` 过滤。
- **诚实性守卫**：落灯缺 `prototype` 时不再静默选中目录第一项（曾导致 20 lm 占位灯算出 1.87 lx），改为显式失败并列出目录清单。
- **工程防呆与配图**：新增 `NO_WINDOW` 静态检查闸，防止 GUI 宿主下子进程闪黑框；`README.md` 配图替换为数据流图与假成功对照图（生成脚本入库）。

## v0.4.0 — 2026-10-27

与平台仓 `optiflow v0.4.0` 同一发布点的源仓快照（`340 passed / 3 skipped`，ruff 0 errors）。
