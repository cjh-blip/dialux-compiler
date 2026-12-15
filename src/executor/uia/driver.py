"""UIA 通道：用 PowerShell + UI Automation 驱动 DIALux evo。

为什么是 PowerShell 而不是 Python 原生
------------------------------------
Python 侧要跑 UIA 需要 ``comtypes``（``uiautomation`` / ``pywinauto`` 都依赖它），
本机三个都没装，而已批准的范围是不加新依赖。PowerShell 的
``UIAutomationClient`` + ``UIAutomationTypes`` 是 Windows 自带的，
且这条链已经在 DIALux evo 14.0 上真机验证跑通过。所以驱动层保持 PowerShell，
Python 只做编排与进度解析。

.ps1 必须是纯 ASCII
-------------------
PowerShell 5.1 会把 UTF-8 的 .ps1 按 GBK 解码，脚本里任何一个中文字符都会让它
在后面某个随机的花括号处报 ``ParserError: UnexpectedToken``。所以中文说明写在
这个 .py 里，.ps1 里一个中文都不许有（有测试钉住这一点）。
"""
from __future__ import annotations

import locale
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

DRIVER_PS1 = resource_path("src/executor/uia/dialux_driver.ps1")

# 进度契约：UIA 通道的步骤表。
# name 与 .ps1 里 Emit 的第一个字段严格对应，改一边必须改另一边（有测试钉住）。
# weight 是实测量级的相对耗时——等权重会让进度条很跳：菜单展开是毫秒级，
# 导入要等 DIALux 重建场景，保存要写 69 KB 的 zip。
STEPS: List[tuple] = [
    ("attach", "挂到 DIALux 进程", 1.0),
    ("activate", "唤起窗口到前台", 1.0),
    ("menu-file", "展开 文件 菜单", 1.0),
    ("menu-import", "展开 导入 子菜单", 1.0),
    ("menu-import-stf", "点击 STF 文件", 1.0),
    ("dialog", "等文件对话框", 2.0),
    ("dialog-filename", "填入 STF 路径", 1.0),
    ("import", "确认导入", 2.0),
    ("import-settled", "等 DIALux 重建场景", 8.0),
    ("save", "保存为 .evo", 6.0),
    ("done", "完成", 0.5),
]

TOTAL_WEIGHT = sum(w for _, _, w in STEPS)
_TITLES = {name: title for name, title, _ in STEPS}
_WEIGHTS = {name: w for name, _, w in STEPS}


@dataclass
class StepEvent:
    """驱动脚本吐出的一步。``progress`` 是按权重累计的 0~100。"""

    name: str
    title: str
    ok: bool
    detail: str
    progress: float


def _parse(line: str) -> Optional[tuple]:
    """解析一行 ``STEP <name> <ok|fail> [detail]``；不是 STEP 行返回 None。"""
    parts = line.strip().split(None, 3)
    if len(parts) < 3 or parts[0] != "STEP":
        return None
    return parts[1], parts[2] == "ok", (parts[3] if len(parts) > 3 else "")


def _decode_console(raw: bytes) -> str:
    """解 tasklist 的输出。

    不能直接用 ``text=True``：那会按进程默认编码解，中文 Windows 的 tasklist 输出是
    GBK（cp936），而本进程若是 UTF-8 模式（PYTHONUTF8 / 3.15 默认），读到 0xd0 这类
    首字节就抛 UnicodeDecodeError；异常发生在 subprocess 的读线程里，``stdout`` 直接
    变成 **None**，调用方再 ``.splitlines()`` 就变成 ``AttributeError: 'NoneType'``
    ——报错指向「没有 splitlines」，与真正的原因（编码）毫无关系。

    2026-11-25 实测：真机链每一步都会先过 ``_pids_of``，所以这一个编码问题会把
    整条 UIA 链路挡在门外，且错误信息完全指错方向。

    顺序：locale 首选 → mbcs（Windows 本地 ANSI）→ gbk → utf-8，全部 ``errors='replace'``。
    进程名和 pid 都是 ASCII，任何一条能解出 ASCII 就够本函数用了。
    """
    for enc in (locale.getpreferredencoding(False), "mbcs", "gbk", "utf-8"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("latin-1", errors="replace")


def _pids_of(process_name: str) -> set:
    """按进程名取 pid 集合。用 tasklist 而不是 psutil——不加新依赖。"""
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {process_name}.exe", "/NH", "/FO", "CSV"],
            capture_output=True,
            **NO_WINDOW,
        )
    except OSError as exc:  # tasklist 不在 PATH 之类：当作「没有这个进程」
        logger.warning("tasklist 起不来（%s），按无进程处理", exc)
        return set()
    raw = proc.stdout or b""
    if not raw.strip():
        return set()
    pids = set()
    for line in _decode_console(raw).splitlines():
        cols = [c.strip('" ') for c in line.split('","')]
        if len(cols) >= 2 and cols[1].isdigit():
            pids.add(int(cols[1]))
    return pids


def blocking_dialogs(process_name: str = "DIALux_x64") -> List[dict]:
    """列出 DIALux 进程里所有可见的 ``#32770`` 模态框。

    为什么必须先查这个
    ------------------
    2026-09-05 实测：只要有一个可见的模态框挂在 DIALux 上，主窗口的 UIA 后代数
    就会从 310 塌成 **3**，于是 ``File``/``Save`` 全部找不到，报出来的却是
    ``menu-file not-found`` 这种完全指错方向的错。上一轮就是被一个从更早的会话
    遗留下来的「重命名」框卡住，白跑了两次真机。

    返回的每一项带 ``is_file_dialog``：带控件 1148（文件名 ComboBoxEx32）的就是
    文件对话框，那是我们自己漏下的，取消掉没有副作用；其它的可能是「是否保存
    更改」这类真问题，**不许自动点**。
    """
    try:
        import win32gui
        import win32process
    except ImportError:  # pragma: no cover - 本机已装，仅防御
        logger.warning("pywin32 不可用，跳过模态框预检")
        return []

    pids = _pids_of(process_name)
    if not pids:
        return []

    found: List[dict] = []

    def _cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetClassName(hwnd) != "#32770":
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid not in pids:
                return True
            found.append({
                "hwnd": hwnd,
                "title": win32gui.GetWindowText(hwnd),
                "is_file_dialog": bool(win32gui.GetDlgItem(hwnd, 1148)),
            })
        except Exception:  # noqa: BLE001 - 枚举期间窗口可能正在销毁
            pass
        return True

    win32gui.EnumWindows(_cb, None)
    return found


def cancel_file_dialogs(process_name: str = "DIALux_x64") -> int:
    """取消遗留的文件对话框（BM_CLICK 到「取消」，控件 id 2），返回取消了几个。

    只动文件对话框。其它模态框留给人判断。
    """
    import time

    try:
        import win32gui
    except ImportError:  # pragma: no cover - 打包版无 pywin32 时降级跳过
        logger.warning("pywin32 不可用，跳过遗留文件对话框清理")
        return 0

    n = 0
    for d in blocking_dialogs(process_name):
        if not d["is_file_dialog"]:
            continue
        cancel = win32gui.GetDlgItem(d["hwnd"], 2)
        if cancel:
            win32gui.SendMessage(cancel, 0x00F5, 0, 0)  # BM_CLICK
            n += 1
            logger.info("取消遗留文件对话框：%s", d["title"])
    if n:
        time.sleep(1.0)
    return n


# 缺陷 8 兜底的时序参数：``proc.wait()`` 返回时保存框可能还在路上，单查一次会
# 扑空。最多 3 次、间隔 400ms、命中即停 → 代价上限 1.2 s（真机上第一次通常就中）。
SAVE_PROMPT_TRIES = 3
SAVE_PROMPT_GAP_S = 0.4


def run_import(
    stf_path: str | Path,
    *,
    on_step: Optional[Callable[[StepEvent], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    timeout_s: int = 180,
) -> List[StepEvent]:
    """把 STF 导入正在运行的 DIALux 并保存，返回逐步事件。

    不负责启动 DIALux——脚本挂的是已经开着的进程。DIALux 冷启动要十几秒且会弹
    欢迎页，那是另一件事，不塞进这里。

    ``cancel_check`` 每读到一行就问一次；返回 True 就杀掉 PowerShell。注意：这只
    能停在**步与步之间**，DIALux 里已经建好的东西不会回滚——停在第 8 步就是一个
    半成品项目。这是明知的取舍，界面上必须如实说，不许假装干净退出。

    抛 ``FileNotFoundError`` 当 .ps1 不见了，``RuntimeError`` 当 PowerShell 起不来。
    脚本自己失败不抛异常——最后一个 StepEvent 的 ``ok`` 是 False，调用方自己判。
    """
    if not DRIVER_PS1.exists():
        raise FileNotFoundError(f"驱动脚本缺失：{DRIVER_PS1}")
    stf = Path(stf_path).resolve()

    # 预检模态框。见 blocking_dialogs 的说明：漏一个可见模态框，后面每一步都会
    # 报「找不到菜单」，把人往完全错的方向带。
    cancel_file_dialogs(process_name)
    # 保存确认框是 WPF 弹窗（不在 blocking_dialogs 的 #32770 枚举里），
    # 先自动应答掉（点「是」=保存），避免它把主窗口 UIA 后代压成 3。
    auto_answer_save_prompt(process_name)
    stuck = [d for d in blocking_dialogs(process_name) if not d["is_file_dialog"]]
    if stuck:
        titles = "、".join(d["title"] or f"hwnd={d['hwnd']}" for d in stuck)
        raise RuntimeError(
            f"DIALux 上挂着未知模态框，先人工处理掉再跑：{titles}。"
            "不自动点是因为它可能是「是否保存更改」这类会丢工作的问题。"
        )

    # 禁触：房间下拉（缺陷 9），任何自动化路径都不许点
    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(DRIVER_PS1),
        "-StfPath", str(stf),
        "-ProcessName", process_name,
    ]
    if target_pid:
        cmd += ["-TargetPid", str(int(target_pid))]
    logger.info("UIA 驱动启动：%s", stf.name)

    events: List[StepEvent] = []
    done_weight = 0.0
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            **NO_WINDOW,
        )
    except OSError as exc:
        raise RuntimeError(f"起不了 PowerShell：{exc}") from exc

    assert proc.stdout is not None
    cancelled = False
    for line in proc.stdout:
        if cancel_check is not None and cancel_check():
            proc.kill()
            cancelled = True
            logger.warning("收到停止请求，已杀掉驱动进程（DIALux 里是半成品）")
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("驱动输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        done_weight += _WEIGHTS.get(name, 1.0)
        ev = StepEvent(
            name=name,
            title=_TITLES.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, done_weight / TOTAL_WEIGHT * 100.0),
        )
        events.append(ev)
        logger.info("[%5.1f%%] %s %s%s", ev.progress, ev.title,
                    "OK" if ok else "失败", f"（{detail}）" if detail else "")
        if on_step is not None:
            on_step(ev)

    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("UIA 驱动超时 %ds，已杀掉", timeout_s)

    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("驱动 stderr：%s", stderr.strip()[:500])
    if cancelled:
        events.append(StepEvent("cancelled", "已停止", False,
                                f"停在第 {len(events)} 步，DIALux 里是半成品",
                                events[-1].progress if events else 0.0))
    else:
        # 缺陷 8 兜底（2026-10-29）：开头那次 auto_answer_save_prompt 只能清掉
        # 「上一次留下的脏状态」，管不了本次导入第 10 步保存之后 DIALux 现弹的
        # 「保存 <工程名> 的修改吗」。真机实测：不在结尾补一次，那个模态框会挂着
        # 把主窗口 UIA 后代压成 3 个，后续任何动作都报「找不到菜单」，把人往
        # 完全错的方向带。这里只点形状确认为保存确认的框（见 autosave.ps1 的硬闸：
        # 同窗口内 Yes+No 两个按钮 + 至少一个 Edit），其它模态框一律不碰。
        #
        # 三处加固（2026-10-30 Mac 审阅）：
        #   ① 兜底不许反噬主流程。这一步跑在「导入已经成功」之后，它自己出任何
        #      异常都不能把整轮结果拉成失败，所以整段包 try/except，只记 warning。
        #      异常不重试：能冒到 Python 这层的（脚本缺失、解释器起不来）是机制
        #      坏了，再试两次只是白等 0.8 s。
        #   ② 时序短重试：proc.wait() 返回时保存框可能还在路上，只查一次会扑空。
        #   ③ 没跑到 done 但答过框，也要留痕——step 名与 done 判据都不动。
        import time

        answered = 0
        for attempt in range(SAVE_PROMPT_TRIES):
            try:
                answered = auto_answer_save_prompt(process_name)
            except Exception as exc:  # noqa: BLE001 - 见 ①
                logger.warning(
                    "导入后应答保存框出异常：%s（不影响本次导入结果；"
                    "若保存框仍挂在 DIALux 上，需要人工点一次）", exc)
                answered = 0
                break
            if answered:
                break
            if attempt < SAVE_PROMPT_TRIES - 1:
                time.sleep(SAVE_PROMPT_GAP_S)
        if answered and events and events[-1].name == "done":
            # 不新增 step 名字：succeeded() 要求最后一步是 done，插一个 post-save
            # 会让整轮被判失败。证据并进 done 的 detail，照样可观察。
            tail = f"导入后应答保存框 {answered} 个"
            events[-1] = StepEvent(
                events[-1].name, events[-1].title, events[-1].ok,
                (events[-1].detail + " | " + tail) if events[-1].detail else tail,
                events[-1].progress,
            )
        elif answered:
            # 没跑到 done（半途失败或被取消）：答过框的事实不能就这么丢了。
            logger.warning(
                "导入后应答保存框 %d 个，但驱动没跑到 done（末步 %s），本次不算成功",
                answered, events[-1].name if events else "无")
    return events


def succeeded(events: List[StepEvent]) -> bool:
    """全部步骤 ok 且跑到了 done 才算成功。"""
    return bool(events) and all(e.ok for e in events) and events[-1].name == "done"


# ---------------------------------------------------------------- 保存弹窗自动应答
#
# BetterGI 思路的适配：它「识别小红框 → 自动响应」，靠视觉模板。DIALux 是 WPF，
# UIA 树可读（本模块全程靠它），所以识别保存弹窗用 UIA 特征匹配，比截图稳：
#   popup 含 AutomationId=Yes 与 No 两个按钮 + 至少一个 Edit = 保存/覆盖确认框
#   （"save file X?"）。命中就点 Yes（保留工作），No 会丢工作。
# 护栏与 cancel_file_dialogs 同源：只认这一种形状，其它模态框一律不碰。
AUTOSAVE_PS1 = resource_path("src/executor/uia/autosave.ps1")


def auto_answer_save_prompt(
    process_name: str = "DIALux_x64",
    timeout_s: int = 60,
) -> int:
    """扫描 DIALux 的保存确认框并自动点「是」（保存），返回处理了几个。

    无模态框/无保存框时返回 0，不抛异常（幂等，可频繁调用）。
    这是 BetterGI「识别→自动响应」的 DIALux 版：不给用户铺路，只在它弹
    「是否保存」时替用户点 Yes，避免每次真机流程被保存框卡住。
    """
    if not AUTOSAVE_PS1.exists():
        raise FileNotFoundError(f"自动保存脚本缺失：{AUTOSAVE_PS1}")
    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(AUTOSAVE_PS1),
        "-ProcessName", process_name,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout_s, **NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("自动保存脚本执行异常：%s", exc)
        return 0
    n = 0
    for line in (r.stdout or "").splitlines():
        m = re.match(r'^STEP find-save-dialog ok hwnd=\d+ saved=(\d+)$', line.strip())
        if m:
            n = int(m.group(1))
    if n:
        logger.info("自动应答保存确认框 %d 个（已点「是」）", n)
    return n
