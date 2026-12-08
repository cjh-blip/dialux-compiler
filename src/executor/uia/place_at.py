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
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .driver import StepEvent, _parse
from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

PLACE_PS1 = resource_path("src/executor/uia/place_luminaire_at.ps1")

#: 单盏的超时预算（秒）。实测每盏 3-6 s，留足余量给慢机器与弹窗。
PER_UNIT_TIMEOUT_S = 12
#: 固定开销：进工具、选类型、保存。
BASE_TIMEOUT_S = 90

#: 单盏步骤名形如 p1/p2/...；必须与 plan/place-done 区分开。
_UNIT_RE = re.compile(r"^p(\d+)$")

#: 判定"工程里已有灯"与清单同位的容差（米）。
#: 5 cm 的依据：2026-12-07 实测 208 工程 .evo 里灯位 z=4.0、图纸 IR 写 z=3.98，
#: 差 2 cm 是 DIALux 落位/回写的舍入，**不是另一盏灯**；容差卡 2 cm 时浮点比较
#: （0.020000000000000018 > 0.02）判不等，去重整批失效、又退回重复落灯。
#: 实际灯间距 >= 0.5 m（208 最小 0.96 m），5 cm 不会误吞相邻灯。
POSITION_TOL_M = 0.05

#: 判定"这是我们起的那个解释器"的命令行特征。宁可漏杀也不能误杀：
#: 只有命令行同时像解释器、又带着本脚本名，才认作孤儿。
_SHELL_HINTS = ("place_luminaire_at", "powershell", "pwsh")


def _taskkill(pid: int) -> bool:
    """按 pid 杀进程树。pid 已退时 taskkill 返回非 0，属于正常情况。"""
    try:
        r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=15, **NO_WINDOW)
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
            **NO_WINDOW,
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


def existing_positions(evo: str | Path) -> List[Tuple[float, float, float]]:
    """读工程里每盏灯的**绝对**坐标（`.evo` 未保存时读到的是上一次落盘的状态）。"""
    from src.executor.evo_inspect import luminaires

    return [tuple(float(v) for v in row["absolute"]) for row in luminaires(evo)]


def partition_existing(
    rows: Iterable[Dict[str, Any]],
    existing: Iterable[Iterable[float]],
    *,
    tol: float = POSITION_TOL_M,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """把清单拆成「还要落」与「工程里已有」，按位置一一抵消。

    为什么不是"工程里已经有灯就整批判死"：落灯中途超时（2026-12-03 三次都停在
    第 22 盏）之后，工程里已有 22 盏，重跑一次本该只补 6 盏。整批拦下等于永远补不上，
    整批重落又是 50 盏——两头都不对。按坐标抵消是唯一既幂等又不重复的路。

    同一位置清单里有两盏（叠装）时，已有几盏就抵几盏，剩下的照落。
    """
    free = [tuple(float(v) for v in pos) for pos in existing]
    todo: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for row in rows:
        hit = -1
        for i, pos in enumerate(free):
            if (abs(row["x"] - pos[0]) <= tol
                    and abs(row["y"] - pos[1]) <= tol
                    and abs(row["z"] - pos[2]) <= tol):
                hit = i
                break
        if hit < 0:
            todo.append(row)
        else:
            free.pop(hit)
            skipped.append(dict(row, matched_at=pos))
    return todo, skipped


def place_luminaires_at(
    placements: Iterable[Dict[str, Any]],
    *,
    evo: Optional[str] = None,
    skip_existing: bool = False,
    match_tol: float = POSITION_TOL_M,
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
        evo: 工程文件路径。``skip_existing=True`` 时**必须**给：只有它能回答
            "工程里已经有哪些灯"。
        skip_existing: 落灯前按坐标去重（幂等重跑）。工程读不出来时**拒绝执行**，
            不退回"读不到就照落"——那正是重复落灯（56 盏）的成因。
        match_tol: 判"同一位置"的容差（米），默认 2 cm。
        target_pid: 指定要驱动的 DIALux 进程。**只要可能存在多个实例就应传**；
            否则脚本按"最新启动且带主窗口"挑选，容易操作到别的工程上。
        save: 落完是否保存。批量落灯建议只在最后保存一次（默认 True）。
        timeout_s: 总超时；不给则按盏数估算（BASE + N × PER_UNIT）。
        cancel_check: 每读到一行 STEP 调用，True 则杀进程（DIALux 内是半成品）。
        on_step: 每个 STEP 事件回调，用于流式进度。

    返回: StepEvent 列表。``place_at_succeeded(events)`` 判断是否全成。
    抛 ValueError 当清单非法或要去重却没给 evo；FileNotFoundError 当 .ps1 缺失；
    RuntimeError 当要去重却读不出工程。
    """
    if not PLACE_PS1.exists():
        raise FileNotFoundError(f"落灯驱动脚本缺失：{PLACE_PS1}")
    rows = normalize(placements)

    todo: List[Dict[str, Any]] = rows
    skipped: List[Dict[str, Any]] = []
    if skip_existing:
        if not evo:
            raise ValueError(
                "skip_existing 需要 evo：不给工程文件就无从知道哪些灯已经在了。"
                "拒绝盲落——重复落灯的 56 盏就是这么来的。")
        try:
            existing = existing_positions(evo)
        except Exception as exc:  # noqa: BLE001 - 包成一句人话再抛
            raise RuntimeError(
                f"要去重但读不出工程里已有的灯：{evo}"
                f"（{type(exc).__name__}: {exc}）；拒绝盲落") from exc
        todo, skipped = partition_existing(rows, existing, tol=match_tol)
        logger.info("落灯去重：清单 %d 盏，工程里已有 %d 盏同位置，需落 %d 盏",
                    len(rows), len(skipped), len(todo))

    events: List[StepEvent] = []
    if skip_existing:
        events.append(StepEvent(
            "existing", "落前对账", True,
            f"清单 {len(rows)} 盏，已有 {len(skipped)} 盏（跳过），需落 {len(todo)} 盏",
            0.0))
        for i, row in enumerate(skipped, 1):
            ev = StepEvent(
                f"x{i}", f"跳过第 {i} 盏（工程里已有）", True,
                "already-at=%.3f,%.3f,%.3f" % (row["x"], row["y"], row["z"]), 0.0)
            events.append(ev)
            if on_step is not None:
                on_step(ev)
        if not todo:
            # 全部已在工程里：一盏都不用落，也不该去动 DIALux。
            for ev in (
                StepEvent("save", "保存", True, "skipped(no-op：没有要落的灯)", 100.0),
                StepEvent("place-done", "落灯收尾", True,
                          f"placed=0/{len(rows)} skipped={len(skipped)}", 100.0),
            ):
                events.append(ev)
                if on_step is not None:
                    on_step(ev)
            return events

    plan = {"placements": todo}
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
            budget = BASE_TIMEOUT_S + PER_UNIT_TIMEOUT_S * len(todo)

        proto_count = len({r["prototype"] for r in todo})
        logger.info("落灯驱动启动：%d 盏 / %d 种型号（save=%s）",
                    len(todo), proto_count, save)

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                **NO_WINDOW,
            )
        except OSError as exc:
            raise RuntimeError(f"起不了 PowerShell：{exc}") from exc

        cancelled = False
        timed_out = {"hit": False}
        assert proc.stdout is not None
        total_units = len(todo)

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

    例外只有一种：清单里的灯**全部**已在工程里（落前对账 ok、无 p 步），
    这次本来就该一盏不落——那是幂等重跑的成功，不是"什么都没做"的成功。
    只有 place-done 而没有对账步（工程里空空如也）仍然判失败。
    """
    if not events:
        return False
    done = any(e.name == "place-done" and e.ok for e in events)
    units = [e for e in events if _UNIT_RE.match(e.name)]
    if not units:
        return done and any(e.name == "existing" and e.ok for e in events)
    if not all(e.ok for e in units):
        return False
    return done
