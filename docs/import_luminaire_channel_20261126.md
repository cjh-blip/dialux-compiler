# 灯具型号导入通道：向导、假成功与挂死（2026-11-26 实测）

**适用范围**：DIALux evo 14.1，`File > Import > 灯具文件`（`ImportLuminaire`）。
**结论一句话**：这条通道**能用，但只对"工程目录里已有的型号"可靠**；导入全新型号
目前会以 `target-not-in-dialog` 明确失败（不是静默假成功）。

---

## 一、这条通道到底有几步

```
① 文件对话框（#32770，标题「载入灯具文件」）
     ComboBoxEx32(1148) → ComboBox(1148) → Edit(1148)   文件名输入框
     Button(1) = 打开        Button(2) = 取消
     ToolbarWindow32(1001)   地址栏，文本形如「地址: D:\some\folder」
② 内嵌向导（不是独立窗口，在主窗口 UIA 树里，LuminaireArrangementTool 标签页下）
     PreviousPage(禁用) / CancelPage / FinishPage
     PART_Input × 5（外壳与配光的 长/宽/高，米）+ 圆形外壳复选框
③ 点 FinishPage 之后，产品才进目录
```

**关键**：第 ② 步不点「完成」，evo 什么都导入不了。这一点曾让整条链路看起来"成功"
却什么也没发生（见第三节）。

日志证据（DIALux 自己的 `DIALux_Logfile_<pid>.log`）：

```
Command: LuminaireCommands:ImportFromFile
Command: WizardCommands:Finish
LumImport: File Format: IES Prototype: 4C-92-04-25-20-FF-E8-FC-DA-A0-34-7C-7A-83-8C-7F
LuminaireObjectProvider: Adding LuminaireFileCatalogItem: 4C-92-04-25-...
Project: Saved
```

---

## 二、判据：只有"能不能选中它"算数

**不要用工程文件里的 `LuminairePrototype` 计数判导入成败。** 导入的是**目录项**，
不写进 `ProjectData.dat`（除非有灯具使用它）。实测同一个工程：

```
导入前  原型 4 / 元素 28 / 字节 127,824
导入后  原型 4 / 元素 28 / 字节 127,824        ← 但目录里确实多了这个型号
```

产品的真实落点：`%LOCALAPPDATA%\DIAL GmbH\DIALux\RecentLuminaires\<GUID>.recent`
（GUID 与日志里的一致）。

**唯一可靠判据**：落灯时在 `CatalogListBox` 里能不能选中它。
`place_luminaire_at` 选不到时会回执 `prototype-not-found` 并**列出目录里实际有哪些
型号**，那是可核对的证据。

---

## 三、两个"假成功"（都已堵掉）

1. **不点完成** → 向导挂在屏幕上等人点，脚本却报 `ok`，保存出来的工程一字未变。
   现在补了 1a) 完成向导，并区分三种回执：
   `wizard=closed` / `wizard=none(already-in-catalog)`（去重，不是失败）/ 失败。
2. **选型失败被吞** → `SelectPrototype` 里既 `Emit` 又 `return`，调用方拿到的是
   `("STEP ...", $false)` 这样的数组，恒为真。表现为：请求一个不存在的型号，
   仍然照落一盏，用的是目录里当前选中的型号。修法：`Emit` 直写 stdout，函数只返回布尔。

---

## 四、两个"挂死"（都已修）

1. **驱动侧同步 `SendMessage` 永不返回**：对话框线程一忙（枚举目录/生成缩略图），
   `WM_SETTEXT` / `BM_CLICK` 就一直等。改 `SendMessageTimeout` + `SMTO_ABORTIFHUNG`；
   点打开先 `PostMessage`（排队不阻塞），若对话框仍在再补一次限时同步点击。
2. **Python 读循环没有超时兜底**：`proc.wait(timeout)` 要等读到 EOF 才执行，进程卡住
   永远到不了（实测外层 580 s 才被杀，驱动侧零输出）。改**看门狗线程**：到点杀进程，
   stdout 关闭后循环结束，并补一条 `timeout` 失败回执。改后 32 s 内给结论。

另外：**兜底搜索不许用 `while` 循环**。单次 `FindFirst` 能挂 121 s，循环里的时间判断
根本执行不到。现在只做一次尝试，失败就明确报错。

---

## 五、仍然不通：全新型号

**现象**：`target-not-in-dialog:<文件名>`。

**已确认的链条**（截图 + 逐控件枚举）：
- `WM_SETTEXT` 把绝对路径写进文件名框后，**画面上确实渲染出来了**；
- 但 `GetWindowText` 和 UIA 读回**都是空**——shell 把编辑框寄宿在 XAML 里；
- 对话框内部文件名状态没有被更新 → 列表里没有这个文件 → 单次搜索找不到 → 明确失败。

也就是说：**文本输入这条路只是"看起来写进去了"**。旧代码把回读当判据，反而每次都
判"没粘上"，退回列表选择；而列表选择只在文件恰好在对话框当前目录时成立。

**下一步方案（抓手已定位）**：
1. 从 `ToolbarWindow32 id=1001` 读对话框**当前目录**（文本形如 `地址: D:\tmp\probe_import`）；
2. 把 IES 复制进该目录（同名则跳过）；
3. 按文件名选中并 `Invoke` —— 完全不依赖文本输入。

在它落地前，图纸灯位只在**工程灯具目录已含该型号**时可用（208 属于这种情况）。

---

## 六、复现命令

```bash
# 全新 IES 首次导入（当前会失败，用来验证修复是否生效）
python D:/tmp/probe_hang/run_hang.py

# 导入 + 落一盏（产品函数层）
python D:/tmp/probe_props/run_new5.py

# 壳侧产品链路（注册表 → handler → runner → UIA）
python D:/tmp/probe_shell_e2e/run_send.py
```

**纪律**：这些必须用 `python -u` 跑，并且不接管道——块缓冲会让"卡住那次"的日志整块丢失。
