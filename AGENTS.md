# AGENTS.md — Dialux Compiler 项目

## 项目目标
将 DWG/PDF/Excel 图纸通过解析→IR→规则引擎→执行器，自动在 DIALux evo 中完成建模。
参考：Mrite（数据驱动）+ BetterGI（视觉操控桌面）。

## 工具分工（2026-09-05 换代：Hermes / claude 子员工 / cc-switch 全部停用）

架构师 2026-09-05 口头定案：「接下来就都用 DSH 桌面版进行开发，claude 跟 hermes 就不用了，
现在都用 deepseek-v4-flash」。以下是现役分工。

| 角色 | 工具 | 职责 | 边界 |
|------|------|------|------|
| 架构师/验收者 | 你（人） | 定 spec、审任务、验收、Git commit | 唯一决策者 |
| 开发执行 | **DSH 桌面版**顶层会话（DeepSeek Harness） | 读写代码、跑门禁、改文档、驱动 DIALux | 直接执行，不再转包 |
| 并行拆分 | DSH `subagent` / `subagent_fork` / `workflow` | 独立子任务、扇出调研 | 结果回主会话，不自行 commit |
| 模型 | **deepseek-v4-flash**（`agent-default-model`） | 全链路 | 配置在 `~/.dsh/settings.yaml` |
| 桌面操控 | 自研 `src/executor/uia/`（PowerShell UIA + Win32 窗口消息；`dialux_driver.ps1` 是唯一真机验证过的驱动） | 驱动 DIALux evo | 见 `KANBAN.md`「computer use 通道」；`dsh-computer-use-win` 插件仅是可选 OCR 后端 |
| 看板 | `KANBAN.md`（人工维护） | 状态流转、验收留痕 | 只追踪不承载执行 |

> 历史体系（**勿再引用**）：Hermes v0.21 + kanban 派单、`claude --agent` 子员工执行、
> 角色库 `~/.claude/agents/`、cc-switch v3.20.1 供模型、`dispatch_claude.sh` 派单脚本、
> Alice / Trae Work / ZCode / Codex / WorkBuddy。这些文件和脚本在磁盘上仍存在但已不在链路里。
> 换代前的规则文本见 git 历史（`ca69fc9` 及更早）。

## 开发流程（2026-09-05 换代版）

0. 动文档或动代码前先跑 `git status`：工作区若有别人的未提交改动，停下问架构师，不在别人的
   半成品上叠改（起因是 2026-09-03 的文档并发改写事故，记述见 `KANBAN.md`「遗留与待决」）
1. 你写 spec（输入/输出/验收标准）或口头给目标
2. DSH 会话直接执行；需要并行或隔离上下文时用 `subagent` / `workflow` 拆分
3. 门禁全绿（`pytest` + `ruff`，数字见 `KANBAN.md`「门禁实测」）
4. 真实图纸 / DIALux 真机验证 → 按 AC rubric 打分（AC 编号定义见 `KANBAN.md`「需求 ID 溯源」，
   引用时必须写清是哪份任务书的 AC-N —— 编号空间已被复用）
5. 回写 `KANBAN.md` done/blocked（必须挂审查意见），你 review 后继续迭代


## 验证与状态入口

- 状态板（唯一现役）：`KANBAN.md`。MVP 进度、验收结论、门禁实测数字、几何口径、遗留项只记在那里；
  本文件与 `README.md` 只放指针，不复述数字。
- 跑起来 / 真实图纸复现：见 `README.md` 快速开始。
- 架构：`docs/architecture.md` 有全层表；**通用工作台**（全抄 BetterGI 架构）在
  `src/workbench/`（Task/Trigger/Flow/Config/Dispatcher）+ `src/tasks/<app>/`（具体软件任务，
  当前 `dialux/`；不绑定 DIALux，Zemax/Transport 复用同骨架）。GUI 启动器 `launcher` 内部跑 Flow 一条龙。
- **DIALux 操作知识**：`docs/dialux-kb/DIALux_evo_官方KB_EN/README.md`（203 篇官方 KB 离线包）。
  真机操作遇卡点先查它（菜单名/按钮名/动作前置条件），查不到再动手试；试出来的新路径回写到该目录，
  不要只留在会话里。
- 门禁命令（解释器用 `D:\dev\anaconda3\python.exe`，本机无 venv）：`python -m pytest tests/ -q`
  与 `python -m ruff check .`；实测结果见 `KANBAN.md`「门禁实测」。
- ruff 条数绑定 ruff 版本与 `.gitignore` 忽略面（ruff 默认尊重 .gitignore），任一变化数字就变；
  仓库无 ruff 配置文件。禁止靠加宽 ruff 配置把门禁做绿，改写选项见 `KANBAN.md`「遗留与待决」。
- IR 权威定义是 `spec/ir.schema.json`（运行时唯一被加载的那份）；`spec/ir-schema.md` 是它的导读。

## 铁律

- **DSH 会话直接执行**（2026-09-05 换代）：不再有「执行者必须是 claude 子员工」的限制，
  也不再区分「总控」与「执行者」。DSH 顶层会话就是执行者；`subagent` 只用于并行与上下文隔离。
- **看板只做追踪**，不承载执行
- **IR schema 是宪法**，解析器/规则引擎/执行器全部围绕它
- **一次只做 1 个 MVP**，不跳步
- **测试是验收标准**，pytest 全绿 ≠ 功能正确，真实图纸 / DIALux 真机验证才算数
- **禁止用 `subprocess.Popen` 直接启动 DIALux**（2026-11-26 实测）。
  agent 沙箱会往进程树注入 `tsbx.dll`，原生计算工作进程 `Dialux.ExtProcCalc.exe`
  在其下 3–4 s fail-fast（`0xC0000409`），表现为"DIALux 计算必崩"，
  但**是观测环境的问题，不是 DIALux 的问题**。
  一律走 `scripts/clean_launch.py`（WMI 启动，父进程 `WmiPrvSE`，无注入）。
  见 `docs/rootcause_sandbox_dll_20261126.md`。
- **判定真机动作成功，必须同时满足 started 与 completed**。
  "进程还活着"不是证据：点击会因前台锁定落到别的窗口，产生假存活；
  这个坑已导致两次错误结论。计算类动作要 `CalculationCommandText` 变成忙标签
  **且**日志出现 `Calculation: Total duration was` **且**读到具体数值。
- **驱动 DIALux UI 前必须先确认工程加载完**（日志同时出现 `Project: Loaded`
  与 `Update check beendet`），窗口出现 ≠ 可操作。
- **不要用 `MainWindowHandle` 定位 DIALux 主窗口**。WMI 启动时系统会把它判给
  一个 76×35 的辅助窗口，按它找子孙控件永远失败。取该 pid 面积最大的顶层 UIA 元素。
  同理 `FindFirst(Children, pid)` 也会先命中那个 76×35 helper 窗（2026-12-09 `report.ps1`
  因此 no-tabrow）：必须 `FindAll(Children)` 后按 `BoundingRectangle` 面积取最大，不是取第一个。
- **UIA 的文本「回读」不能当写入成功的判据**（2026-11-26 截图实证）：shell 对话框
  把编辑框寄宿在 XAML 里，`WM_SETTEXT` 写得进去、画面也渲染出来，
  但 `GetWindowText` 与 UIA 读回**都是空**。判据只能是"下一步发生了什么"。
- **不许用同步 `SendMessage` 驱动 DIALux 对话框**：目标线程一忙就永不返回。
  用 `SendMessageTimeout` + `SMTO_ABORTIFHUNG`；要"点一下"就用 `PostMessage` 排队。
  动作消息（BM_CLICK）同样会挂死：点保存按钮弹出「文件已存在」确认框时，按钮的 WM_COMMAND
  阻塞在模态框上、`SendMessage` 永不返回（2026-12-09 `gate-save-appear` 挂死）。动作消息也走
  `SendMessageTimeout(SMTO_ABORTIFHUNG)`，弹出来的模态框交给后续循环识别并应答。
- **不许用 `while` 循环包 UIA `FindFirst` 来"等"**：单次调用可阻塞 121 s，
  循环里的时间判断根本执行不到。要么单次尝试后明确失败，要么把等待交给外部看门狗。
- **长驻子进程必须有看门狗**：只在读到 EOF 之后才 `wait(timeout)` 是假超时。
  到点直接杀进程并补一条失败回执。见 `docs/import_luminaire_channel_20261126.md`。
- **说「做不到」之前，先写清探的是哪个状态**（2026-12-07 换来的）：计算元件曾被判「无坐标输入框、
  唯一剩余脆点」，实质是只看了「选中已有元件」一个状态，没试放置流程。任何「没有某能力」
  的结论必须标明当前处于哪个界面状态、还试过哪些。同理，改一条旧结论时要 grep 全库旧断言
  一次性改完——本次三份文档各留一套说法（不需要点画布 / 选中后不可改 / 唯一脆点），
  差点让下一个人按错的那份动手。

- **MSAA 列表项选中用 `accSelect(TAKEFOCUS|TAKESELECTION)`，不是 `accDoDefaultAction`**
  （2026-12-09 真机实锤）：打印对话框的打印机列表是 SysListView32，条目 MSAA「默认动作」
  是双击不是选中——`accDoDefaultAction` 选中没落住，打印发去默认实体打印机，另存窗永不出现
  （`gate-save-appear` 卡死）。列表对象的 `accSelect(3, childIdx)`（TAKEFOCUS=1|
  TAKESELECTION=2，合 3）才是契约级选中；`accDoDefaultAction` 只作最后兜底并打独立 via 标签。
- **「落灯 N 盏 / placed=N」回执不证明落对了型号**（2026-12-09：回执 `placed=12` 但 12 盏全是
  20 lm 占位灯、照度 1.87 lx）。型号选择器（`prototype`）为空时旧代码静默选目录第一项。
  缺型号必须人话失败并带目录清单，不许兜底猜——这是「假成功」的一种。
- **「无灯解析」≠「剥掉所有灯」**（2026-12-09）：`dxf_lum=None` 只跳过独立灯具图，布局图自身
  画的灯符号仍进 IR → 无灯 STF 其实 `NrLums=3` → DIALux 里 3 个红标记。要真正无灯，
  导 STF 前显式清空 `space.luminaires`，并回读 STF 的 `NrLums` 断言为 0。

## MVP 路线

| MVP | 内容 | 验收 | 状态 |
|-----|------|------|------|
| 1 | DWG → 房间多边形预览 | 真实图纸抽出房间 JSON，肉眼对齐 | ✅ 已验收 |
| 2 | IR → DIALux 建空房间 | 只建几何，不放灯 | ✅ 几何回环已验收（2026-09-05） |
| 3 | 灯具表 → 在已有房间上布灯 | 坐标正确，型号匹配 | 进行中（P0 已破：会员门禁判据 + ListItem accept；放灯链路已产品化：`demo_run --luminaires auto` 一条命令建壳+放两批灯 + GUI 启动器 `launcher.exe`（BetterGI 式：启动按钮+同时启动 DIALux 开关），2026-09-07 真机验证；落位口径已定=自动排布（非图纸毫米级原位），见 `KANBAN.md` + `docs/plan-mvp3-luminaire.md`） |
| 4 | 计算 + 报告抽取 | 自动计算，抽照度/功率密度 | 进行中（计算通道 `7b824a1` 含三态判定，报告抽取已出 5 件产物；计算面/点口径 12-08 定为三态（面 / 点 / 问人）：规整大桌走面、异形小桌走点、圆桌问人；点通道与逐面回读已真机通，细节见 `docs/point_vs_surface_scope_20261208.md` 与 `KANBAN.md` MVP4） |
| 5 | 视觉自愈 + 异常处理 | 弹窗识别、重试、日志 | 未开始 |

进度细节与验收证据只在 `KANBAN.md`，本表只给状态词。

## 成本与配置

- 模型：**deepseek-v4-flash**，配置在 `~/.dsh/settings.yaml` 的 `agent-default-model`。
- **本会话无图像输入能力**：`settings.yaml` 里三个 provider 的模型全声明 `input: [ text ]`，
  截图判读靠 UIA 文本 + Windows OCR，不靠视觉模型。要开视觉需在 settings.yaml 里加
  `input: [ text, image ]` 的模型条目。
- DIALux evo 14.0 的 **9 项 Pro 附加功能 2026-09-08 到期**（`DxImportLuminaire` 等，
  清单见 `KANBAN.md`「家具库 / 灯具库实核」）；**STF 导入 / 基础建模 / 存 `.evo` 不在名单里**，
  主路径不受影响。

## 代码审查铁律

> 借鉴 BetterGI AGENTS.md 的审查优先级清单，做高风险改动时统一自查。
> 审查顺序：崩溃 > 死锁/资源泄漏/数据竞争 > 错误处理 > 风格。

### 1. 稳定性与资源
- **子进程必须等待/清理**：调用 ODA/DIALux/OCR 等外部进程时，必须 `subprocess.run(..., timeout=...)` 或 `Popen` + `wait`；退出时杀进程树（参考 Mrite 的 process-manager.js）。
- **文件/流必须释放**：`with open(...)`, `with tempfile.TemporaryDirectory()`；`Mat/Bitmap/Stream` 式资源在 dialux 主要是图片/DXF 文档，同样 `with` 或显式 `close()`。
- **临时目录必须清理**：`tempfile.TemporaryDirectory` 或 `try/finally: shutil.rmtree(..., ignore_errors=True)`。

### 2. 并发与状态
- **全局可变状态禁止偷偷改**：截图对象、键鼠状态、DIALux COM 句柄等共享资源必须显式加锁或走单线程；BetterGI 的 `PostMessage/SendInput` 共享状态冲突是前车之鉴。
- **CancellationToken 思维**：长任务函数应接受可选的取消信号（未来 MVP5 的 `cancel_event`），循环内定期检查，避免键鼠长任务停不下来。
- **单位/坐标必须显式**：米 vs 毫米、Z 轴方向、全局原点在改动几何/导出代码时必须写清楚注释；禁止隐式混用。

### 3. 错误处理
- **裸异常禁止直接抛给用户**：外部 API/子进程/DIALux 弹窗错误应翻译成"中文 + 可行动作"，参考 Mrite 的 `normalizeTaskErrorMessage`。
- **编码问题（GBK vs UTF-8）**：Windows 中文环境下子进程输出、文件读写必须显式声明 `encoding="utf-8", errors="replace"`，这是 test_smoke 编码 bug 的教训。
  - **2026-10-22 第十批修正补充（第九枪 ui= 损耗实证）**：PowerShell 5.1 向重定向管道写的非 ASCII 字节按**机器 OEM 码表**（中文机＝GBK/cp936），对这种管道盲读 utf-8+replace 会把中文现场变成 U+FFFD（EF BF BD）。report 链改法＝ps1 头部显式声明 `[Console]::OutputEncoding=UTF8` ＋ python 二进制读行走 `_decode_pipe`（utf-8 先、gbk 兜底）；断言见 `tests/test_report_pipe_encoding.py`。其余 runner（ugr/driver/luminaire/furniture 等）仍是旧盲读口径，同病未修、待样本触发再跟进。
- **None/空值必须有兜底**：`KeyMouseExecutor._locate_control` 这类控件定位函数，找不到时要么返回明确的 `None` 让上层走降级，要么抛明确异常，不能静默失败。
- **兜底动作不许反噬主流程**：给已成功的流程补一个补救/清理/应答步骤时，这一步自己出任何异常都不能把整轮判成失败。写法：`try/except` 只记 `logger.warning` 并写清「不影响本次结果」，返回值先置默认（2026-10-30 缺陷 8：`auto_answer_save_prompt` 裸调，一旦抛异常就把一次已导好的工程报成失败）。同类：**发按键类复位（ESC 等）前必须先抢回主窗口焦点并回读确认**，焦点还在模态框上时按 ESC 关掉的是那个框，复位变成带副作用的空动作。
- **兜底要有测试钉住**：没有测试的兜底路径下次改动就会退化。断言要能因为「去掉 try/except」或「把重试次数改小」而变红（2026-10-30 变异验证口径）。

### 4. 风格与可维护（ruff 不放宽）
- **E702（多语句一行）**：拆成多行。
- **F401（未用 import）**：删掉或加 `# noqa: F401` 并注释原因。
- **E741（l/O/I 变量名）**：改成 `length`/`idx` 等可读名字。
- **F541（f-string 无占位符）**：改普通字符串或加占位符。
- **禁止靠放宽 ruff 配置把门禁做绿**。
