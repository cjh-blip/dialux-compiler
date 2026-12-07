"""按显式坐标逐盏落灯（不依赖自动排布、不依赖 IFC / STF 灯具段）。

为什么单独一个模块
------------------
`place_luminaires()` 走的是 ``ArrangementFromSpace`` 自动排布——DIALux 按房间
自己算网格，出来的位置**不是图纸位置**（KANBAN 记录：4x4 会被重算成 4x3，
间距变成"房间/列数"的均分）。而真实项目里灯位是图纸给定的，必须逐位复现。

本模块走的是另一条已实测成立的通道（2026-11-25，DIALux evo 14.1）：

    选灯具类型 → aid_DrawPoint 点一下创建 → 对象选中后出现属性面板
    → 用 PositionVectorControl_X/Y/Z + RotationVectorControl_Z 数值回写
    → 保存

关键实测结论（见 ``docs/probe_place_luminaire_20261125.md``）：

* 点击画布只是"创建手势"，真正坐标由数值框决定，**不是像素定位**；
* 写入值逐位落进 ``.evo``（原点与朝向矩阵都核对过）；
* 16 盏批量落位零失败。

用法::

    from src.executor.uia.place_at import place_luminaires_at
    events = place_luminaires_at(
        [{"x": 1.0, "y": 2.0, "z": 4.0, "rot_z": 0, "prototype": "NPTLED351"}],
    )
    ok = place_at_succeeded(events)
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .driver import StepEvent, _parse
from src.core.env import powershell_exe, resource_path

logger = logging.getLogger(__name__)

PLACE_PS1 = resource_path("src/executor/uia/place_luminaire_at.ps1")

#: 单盏的超时预算（秒）。实测每盏 3-6 s，留足余量给慢机器与弹窗。
PER_UNIT_TIMEOUT_S = 12
#: 固定开销：进工具、选类型、保存。
BASE_TIMEOUT_S = 90

#: 单盏步骤名形如 p1/p2/...；必须与 plan/place-done 区分开。
_UNIT_RE = re.compile(r"^p(\d+)$")

#: 判定"这是我们起的那个解释器"的命令行特征。宁可漏杀也不能误杀：
#: 只有命令行同时像解释器、又带着本脚本名，才认作孤儿。
_SHELL_HINTS = ("place_luminaire_at", "powershell", "pwsh")


def _taskkill(pid: int) -> bool:
    """按 pid 杀进程树。pid 已退时 taskkill 返回非 0，属于正常情况。"""
    try:
        r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _children_with_cmdline(pid: int) -> List[tuple]:
    """直接子进程的 ``(pid, 命令行)``。

    Windows 不重写 PPID：shim 退出后，它拉起的真解释器仍是"父 pid = shim"，
    所以**父进程已死照样查得到**。这是 ``taskkill /T`` 唯一够不着的那一段
    （2026-12-07 实测：shim 先退，426 s 预算到点没杀掉，600 s 还是外层杀的）。
    """
    if os.name != "nt":
        return []
    script = (
        'Get-CimInstance Win32_Process -Filter "ParentProcessId=%d" | '
        'ForEach-Object { $_.ProcessId.ToString() + "`t" + $_.CommandLine }' % pid
    )
    try:
        r = subprocess.run(
            [powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=20,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out: List[tuple] = []
    for line in (r.stdout or "").splitlines():
        head, _, cmd = line.partition("\t")
        head = head.strip()
        if head.isdigit():
            out.append((int(head), cmd.strip()))
    return out


def _terminate_tree(proc) -> str:
    """终止 proc 及其子孙，返回做了什么（写日志、也给测试断言）。

    两条路都要走：
    1. ``taskkill /T``——shim 还活着时，树是完整的，这一条就够；
    2. 按 ParentProcessId 反查——shim 已退时树断了，只剩孤儿握着管道。
       不补这一步，读循环永远等不到 EOF，超时形同虚设。
    """
    if os.name != "nt":
        try:
            proc.kill()
            return "kill"
        except OSError:
            return "kill-failed"

    notes: List[str] = []
    if _taskkill(proc.pid):
        notes.append("tree")

    for child_pid, cmdline in _children_with_cmdline(proc.pid):
        low = (cmdline or "").lower()
        if any(h in low for h in _SHELL_HINTS):
            if _taskkill(child_pid):
                notes.append("orphan:%d" % child_pid)

    return "+".join(notes) if notes else "none"


def _read_mark(path: Path, budget_s: float) -> str:
    """读驱动脚本留下的"最后一步"，拼成一句人话；读不到就返回空串。

    文件内容形如 ``p22.pos-write 412345``——标签 + 进入该步时的毫秒。
    卡住时这就是唯一能指认现场的证据：STEP 流停在最后一条成功步，
    真正没返回的那一步根本没机会 emit。
    """
    try:
        raw = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""
    if not raw:
        return ""
    label, _, ms = raw.partition(" ")
    label = label.strip()
    if not label or not ms.strip().isdigit():
        return ""
    # 预算已到，说明从进入该步到现在都没再动过
    stuck = max(0.0, budget_s - int(ms) / 1000.0)
    return "最后一步 %s（进入后约 %.0fs 无进展）；" % (label, stuck)


def normalize(placements: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """校验并规整落灯清单；任何非有限数值都直接拒绝，不做静默修正。

    按 prototype 分组排序：把同一型号排在一起，减少"切类型"的次数。
    分组用稳定排序，组内保持调用方给的顺序，便于日志比对。
    """
    rows: List[Dict[str, Any]] = []
    for i, raw in enumerate(placements):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {i + 1} 条落灯记录不是对象：{type(raw).__name__}")
        try:
            x = float(raw["x"])
            y = float(raw["y"])
            z = float(raw["z"])
        except KeyError as exc:
            raise ValueError(f"第 {i + 1} 条落灯记录缺字段 {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {i + 1} 条落灯坐标不是数值：{exc}") from exc
        for name, v in (("x", x), ("y", y), ("z", z)):
            if not math.isfinite(v):
                raise ValueError(f"第 {i + 1} 条落灯 {name} 不是有限数：{v!r}")
        rot = raw.get("rot_z", 0.0)
        try:
            rot_z = float(rot) if rot is not None else 0.0
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {i + 1} 条落灯 rot_z 不是数值：{rot!r}") from exc
        if not math.isfinite(rot_z):
            raise ValueError(f"第 {i + 1} 条落灯 rot_z 不是有限数：{rot_z!r}")
        rows.append({
            "x": x, "y": y, "z": z, "rot_z": rot_z,
            "prototype": str(raw.get("prototype") or "").strip(),
        })
    if not rows:
        raise ValueError("落灯清单为空：至少要一盏，否则没有可验证的对象")
    # 稳定分组：同型号相邻
    return sorted(rows, key=lambda r: r["prototype"])


def place_luminaires_at(
    placements: Iterable[Dict[str, Any]],
    *,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    save: bool = True,
    timeout_s: Optional[int] = None,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """在当前 DIALux 工程里按坐标逐盏落灯，可选保存。

    参数:
        placements: 每条含 ``x/y/z``（米），可选 ``rot_z``（度）、``prototype``
            （DIALux 灯具目录里条目的名称子串，如 ``NPTLED351``）。``prototype``
            为空时用目录第一项——只在"工程里只有一种灯"时安全。
        target_pid: 指定要驱动的 DIALux 进程。**只要可能存在多个实例就应传**；
            否则脚本按"最新启动且带主窗口"挑选，容易操作到别的工程上。
        save: 落完是否保存。批量落灯建议只在最后保存一次（默认 True）。
        timeout_s: 总超时；不给则按盏数估算（BASE + N × PER_UNIT）。
        cancel_check: 每读到一行 STEP 调用，True 则杀进程（DIALux 内是半成品）。
        on_step: 每个 STEP 事件回调，用于流式进度。

    返回: StepEvent 列表。``place_at_succeeded(events)`` 判断是否全成。
    抛 ValueError 当清单非法；FileNotFoundError 当 .ps1 缺失。
    """
    if not PLACE_PS1.exists():
        raise FileNotFoundError(f"落灯驱动脚本缺失：{PLACE_PS1}")
    rows = normalize(placements)

    plan = {"placements": rows}
    tmp = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    mark = tempfile.NamedTemporaryFile(
        "w", suffix=".mark", delete=False, encoding="ascii")
    plan_path: Optional[Path] = None
    mark_path: Optional[Path] = None
    try:
        json.dump(plan, tmp, ensure_ascii=False)
        tmp.close()
        plan_path = Path(tmp.name)
        mark.close()
        mark_path = Path(mark.name)

        cmd = [
            powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(PLACE_PS1),
            "-PlanPath", str(plan_path),
            "-ProcessName", process_name,
            "-StatePath", str(mark_path),
        ]
        if target_pid and int(target_pid) > 0:
            cmd += ["-TargetPid", str(int(target_pid))]
        if save:
            cmd.append("-Save")

        budget = timeout_s
        if budget is None:
            budget = BASE_TIMEOUT_S + PER_UNIT_TIMEOUT_S * len(rows)

        proto_count = len({r["prototype"] for r in rows})
        logger.info("落灯驱动启动：%d 盏 / %d 种型号（save=%s）",
                    len(rows), proto_count, save)

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except OSError as exc:
            raise RuntimeError(f"起不了 PowerShell：{exc}") from exc

        events: List[StepEvent] = []
        cancelled = False
        timed_out = {"hit": False}
        assert proc.stdout is not None
        total_units = len(rows)

        def _kill_on_budget() -> None:
            # 读循环会一直阻塞在 readline 上，排在它后面的 `proc.wait(timeout=budget)`
            # 根本轮不到——2026-12-03 三次落灯都是这样被外层 600 s 看门狗杀掉的。
            # 到点必须先把**管道那头**弄死，读循环才会返回 EOF：
            # 只杀 shim 没用（真 pwsh 还活着），只杀自己这个 pid 也没用（shim 早退了），
            # 所以交给 `_terminate_tree` 两条路都走一遍。
            timed_out["hit"] = True
            note = _terminate_tree(proc)
            logger.warning("落灯超预算 %ds，已终止（%s）", budget, note)

        watchdog = threading.Timer(budget, _kill_on_budget)
        watchdog.daemon = True
        watchdog.start()
        try:
            for line in proc.stdout:
                if cancel_check is not None and cancel_check():
                    proc.kill()
                    cancelled = True
                    logger.warning("收到停止请求，落灯中止（DIALux 内是半成品）")
                    break
                parsed = _parse(line)
                if parsed is None:
                    if line.strip():
                        logger.debug("落灯输出（非 STEP）：%s", line.rstrip())
                    continue
                name, ok, detail = parsed
                # 进度：p<n> 步按盏数推进，其余步按固定比例。
                # 判据必须是「p + 纯数字」——早期写成 startswith("p")，把 plan 和
                # place-done 也当成落灯步，日志里出现「落第 lan 盏」（2026-11-25 真机抓出）。
                m_unit = _UNIT_RE.match(name)
                done_units = sum(1 for e in events if _UNIT_RE.match(e.name))
                if m_unit:
                    progress = min(99.0, done_units / max(1, total_units) * 100.0)
                elif name == "save":
                    progress = 99.0
                elif name == "place-done":
                    progress = 100.0
                else:
                    progress = min(5.0, done_units / max(1, total_units) * 100.0)
                ev = StepEvent(
                    name=name,
                    title=f"落第 {m_unit.group(1)} 盏" if m_unit else name,
                    ok=ok,
                    detail=detail,
                    progress=progress,
                )
                events.append(ev)
                logger.info("[%5.1f%%] %s %s%s", ev.progress, ev.title,
                            "OK" if ok else "失败", f"（{detail}）" if detail else "")
                if on_step is not None:
                    on_step(ev)
        finally:
            watchdog.cancel()

        try:
            # 读循环结束说明管道已关，正常情况下进程此刻也已退；给 10 s 收尾即可。
            # 还等满 budget 的话，树杀失败时会把一次超时拖成两次。
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_tree(proc)
            logger.error("落灯驱动超时 %ds，进程仍在（已补杀一次）", budget)
        if timed_out["hit"]:
            placed = sum(1 for e in events if _UNIT_RE.match(e.name) and e.ok)
            where = _read_mark(mark_path, budget)
            events.append(StepEvent(
                "timeout", "落灯超时", False,
                f"超时 {budget}s 已中止；{where}"
                f"步骤流里落成 {placed}/{total_units} 盏，"
                "工程里到底几盏要看保存后的 .evo",
                99.0))
        # 进程还活着时绝不能 read()：没有 EOF 的管道会把它变成第二个阻塞点，
        # 前面修的 stdout 就白修了。读不到就明说读不到，不装作读过了。
        stderr = ""
        if proc.stderr is not None:
            if proc.poll() is None:
                logger.debug("落灯进程未退出，stderr 不读（避免二次阻塞）")
            else:
                try:
                    stderr = proc.stderr.read() or ""
                except (OSError, ValueError):
                    stderr = ""
        if stderr.strip():
            logger.warning("落灯 stderr：%s", stderr.strip()[:300])
        if cancelled:
            events.append(StepEvent(
                "cancelled", "已停止", False,
                "停在落灯中途，DIALux 里是半成品",
                events[-1].progress if events else 0.0))
        return events
    finally:
        for p in (plan_path, mark_path):
            if p is None:
                continue
            try:
                p.unlink()
            except OSError:
                pass


def place_at_succeeded(events: List[StepEvent]) -> bool:
    """是否每盏都 ok 且跑到收尾步。

    **不接受"部分成功"**：少落一盏就意味着图纸灯位与实算不是同一个方案，
    下游数量校验会失败，这里提前判死比让它带病往下走安全。
    """
    if not events:
        return False
    units = [e for e in events if _UNIT_RE.match(e.name)]
    if not units:
        return False
    if not all(e.ok for e in units):
        return False
    return any(e.name == "place-done" and e.ok for e in events)
