"""产品级布灯通道：导入灯具 IES + ArrangementFromSpace 自动排布 + 保存。

这是「软件真跑放灯」的执行入口——把此前真机手工验证过的链路（导入型号 →
切灯具布置工具 → 选原型 → 自动排布 → 保存）固化为可被 demo_run.py 调用的
产品代码。调用方只需给一个合规的会员厂商 IES 文件路径。

用法::

    from src.executor.uia.luminaire import place_luminaires
    events = place_luminaires(
        "build/ies/fixed/NPTLED351_NVC.IES",
        prototype_name="NPTLED351", count_x=4, count_y=4,
    )
    ok = succeeded(events)

依赖: ``luminaire.ps1``（纯 ASCII，PowerShell UIA 驱动，同 driver.ps1 约束）。
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import List, Optional

from .driver import StepEvent, _parse
from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

LUMINAIRE_PS1 = resource_path("src/executor/uia/luminaire.ps1")

# STEP 顺序（与 .ps1 Emit 对应）。权重平均，因为每步都是秒级 UI 操作。
_LUM_STEPS = {
    "lum-import": "导入灯具型号",
    "lum-import-requested": "已提交导入（未验证）",
    "lum-tool": "切换灯具工具",
    "lum-select": "选定当前灯具",
    "lum-arrange": "自动排布灯具",
    "lum-save": "保存工程",
    "lum-done": "完成",
}


def place_luminaires(
    ies_path: str | Path,
    *,
    prototype_name: str = "",
    count_x: int = 0,
    count_y: int = 0,
    process_name: str = "DIALux_x64",
    timeout_s: int = 180,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """把指定灯具 IES 导入当前 DIALux 工程并按空间自动排布、保存。

    参数:
        ies_path: 合规会员厂商 IES/LDT/GLDF 文件路径（MANUFAC 有厂商名，避免 paywall）。
        prototype_name: CatalogListBox 里选定的原型名；空则从文件名推导。
        count_x/count_y: 排布网格行列数；0 = 让 DIALux 按空间自动决定。
        cancel_check: 每读一行调用，返回 True 时中止（停在步与步之间，DIALux 内是半成品）。
        on_step: 每个 STEP 事件到达时回调（队列 E 阶段1 新增，默认 None 不改行为；流式进度用）。

    返回: StepEvent 列表；``succeeded(events)`` 判断是否跑完。
    抛 FileNotFoundError 当 .ps1 或 ies 缺失；RuntimeError 当 PowerShell 起不来。
    """
    if not LUMINAIRE_PS1.exists():
        raise FileNotFoundError(f"布灯驱动脚本缺失：{LUMINAIRE_PS1}")
    ies = Path(ies_path)
    if not ies.exists():
        raise FileNotFoundError(f"灯具文件不存在：{ies}")

    # 预检模态框：复用 driver.py 的保存弹窗自动应答，避免导入到一半被确认框卡住
    try:
        from .driver import auto_answer_save_prompt
        auto_answer_save_prompt(process_name)
    except Exception:  # pragma: no cover - 预检失败不应阻塞主流程
        logger.debug("保存弹窗预检跳过")

    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(LUMINAIRE_PS1),
        "-IesPath", str(ies.resolve()),
        "-ProcessName", process_name,
    ]
    if prototype_name:
        cmd += ["-PrototypeName", prototype_name]
    if count_x > 0:
        cmd += ["-CountX", str(count_x)]
    if count_y > 0:
        cmd += ["-CountY", str(count_y)]

    logger.info("布灯驱动启动：%s（%s）", ies.name,
                f"{count_x}x{count_y}" if count_x > 0 else "自动网格")

    events: List[StepEvent] = []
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
            logger.warning("收到停止请求，布灯中止（DIALux 内是半成品）")
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("布灯输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        ev = StepEvent(
            name=name,
            title=_LUM_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, len(events) / len(_LUM_STEPS) * 100.0),
        )
        events.append(ev)
        logger.info("[%5.1f%%] %s %s%s", ev.progress, ev.title,
                    "OK" if ok else "失败", f"（{detail}）" if detail else "")
        if on_step is not None:
            on_step(ev)
        if not ok:
            # 失败即停：脚本已在失败处 exit 1
            break
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("布灯驱动超时 %ds，已杀掉", timeout_s)
    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("布灯 stderr：%s", stderr.strip()[:300])
    if cancelled:
        events.append(StepEvent("cancelled", "已停止", False,
                                "停在布灯中途，DIALux 里是半成品",
                                events[-1].progress if events else 0.0))
    return events


def _last_ok(events: List[StepEvent]) -> bool:
    """是否跑到完成步且全 ok。"""
    return (bool(events) and all(e.ok for e in events)
            and events[-1].name in ("lum-done", "rep-done"))


def import_succeeded(events: List[StepEvent]) -> bool:
    """只导入模式的成败：停在 ``lum-import-requested`` 且全程 ok。

    **这不等于"型号已在工程里"。** 实测（2026-11-26）：导入一份光通不同、
    工程里没有的 IES 后保存，工程的原型数与字节数都不变，文件名在
    ``ProjectData.dat`` 里出现 0 次——DIALux 不回报它是否接受了文件。
    所以本函数只证明"导入流程走完了"，真正是否可用要由后续选型/落灯来验。
    """
    return (bool(events) and all(e.ok for e in events)
            and events[-1].name == "lum-import-requested")


def _read_mark(path: Path, budget_s: float) -> str:
    """读驱动脚本留下的「最后一步」，拼成一句人话；读不到就返回空串。

    文件内容形如 ``import.item-invoke 412345``——标签 + 进入该步时的毫秒。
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
    stuck = max(0.0, budget_s - int(ms) / 1000.0)
    return "最后一步 %s（进入后约 %.0fs 无进展）" % (label, stuck)


def import_luminaire(
    ies_path: str | Path,
    *,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    timeout_s: int = 150,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """只把灯具型号导入当前工程的灯具目录，不排布、不保存。

    为什么需要这个动作：按图纸坐标落灯时，落灯脚本是"在工程灯具目录里找一个
    已有原型"，所以型号必须先进入目录。既有的两条路都不能用 ——
    ``place`` 会连 ``ArrangementFromSpace`` 一起做（覆盖坐标与数量），
    ``replace`` 只对已存在的灯具换原型。导入结果留在内存里，后续落灯动作保存。

    **已知限制（2026-11-26 实测）**：DIALux 不回报文件是否被接受。给一份工程里
    没有、光通也不同的 IES 走完流程后，保存的工程里原型数（4→4）与字节数都不变，
    文件名在 ``ProjectData.dat`` 里出现 0 次。所以本动作"成功"只代表流程走完，
    不代表型号真的可用；判据必须是"落灯时能不能选中这个原型"。
    """
    if not LUMINAIRE_PS1.exists():
        raise FileNotFoundError(f"布灯驱动脚本缺失：{LUMINAIRE_PS1}")
    ies = Path(ies_path)
    if not ies.exists():
        raise FileNotFoundError(f"灯具文件不存在：{ies}")

    try:
        from .driver import auto_answer_save_prompt
        auto_answer_save_prompt(process_name)
    except Exception:  # pragma: no cover - 预检失败不应阻塞主流程
        logger.debug("保存弹窗预检跳过")

    mark = tempfile.NamedTemporaryFile(
        "w", suffix=".mark", delete=False, encoding="ascii")
    mark.close()
    mark_path = Path(mark.name)
    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(LUMINAIRE_PS1),
        "-IesPath", str(ies.resolve()),
        "-ProcessName", process_name,
        "-Mode", "import",
        "-StatePath", str(mark_path),
    ]
    if target_pid:
        cmd += ["-TargetPid", str(int(target_pid))]
    logger.info("只导入灯具型号：%s", ies.name)

    events: List[StepEvent] = []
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

    def _watchdog() -> None:
        """看门狗：UI 卡住时也要能退出。

        2026-11-26 实测：驱动侧同步 SendMessage 打到一个忙着的对话框会永不返回，
        stdout 一直开着，读循环因此永远阻塞——`proc.wait(timeout)` 在读到 EOF
        之后才执行，根本兜不住（一次真实挂死：外层 580 s 才被杀）。所以超时必须
        由**杀进程**来触发：进程一死 stdout 关闭，循环自然结束。
        """
        if proc.poll() is None:
            timed_out["hit"] = True
            logger.error("导入驱动超时 %ds，已杀掉", timeout_s)
            try:
                proc.kill()
            except Exception:  # noqa: BLE001 - 杀不掉也不能再抛
                pass

    timer = threading.Timer(timeout_s, _watchdog)
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel_check is not None and cancel_check():
                proc.kill()
                cancelled = True
                logger.warning("收到停止请求，导入中止")
                break
            parsed = _parse(line)
            if parsed is None:
                continue
            name, ok, detail = parsed
            ev = StepEvent(name=name, title=_LUM_STEPS.get(name, name),
                           ok=ok, detail=detail, progress=100.0 if ok else 50.0)
            events.append(ev)
            if on_step is not None:
                on_step(ev)
            if not ok:
                break
    finally:
        timer.cancel()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()

    if timed_out["hit"]:
        events.append(StepEvent(
            "timeout", "导入超时", False,
            f"驱动 {timeout_s}s 未返回（界面卡住），已杀进程；"
            f"{_read_mark(mark_path, timeout_s)}", 0.0))

    if cancelled:
        events.append(StepEvent("cancelled", "已停止", False, "导入中途被中止", 0.0))
    try:
        mark_path.unlink()
    except OSError:
        pass
    return events


_REPLACE_STEPS = {
    "lum-import": "导入新灯具型号",
    "lum-tool": "切换灯具工具",
    "rep-pick": "开启点灯位选择",
    "rep-source": "选定要替换的灯具类型",
    "rep-target": "选定新灯具",
    "rep-apply": "套用替换",
    "rep-save": "保存工程",
    "rep-done": "完成",
}


def replace_luminaires(
    ies_path: Optional[str | Path] = None,
    *,
    source_prototype: str = "",
    prototype_name: str = "",
    source_count: int = 0,
    source_ordinal: int = 0,
    assume_selected: bool = False,
    scope: str = "all",
    process_name: str = "DIALux_x64",
    timeout_s: int = 180,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """把当前工程里已有灯具的配光替换成新 IES，保留坐标/朝向/数量。

    scope="all"：替换当前类型的所有灯具，必须给 source_prototype（旧型号名）。
    scope="selected"：替换当前已选中的灯具，调用方须先在 DIALux 里选中。

    ``ies_path`` 可空（2026-11-25 起）：空表示**不导入新型号**，直接把源类型换成
    工程灯具目录里已有的另一个型号（由 ``prototype_name`` 指定）。同一工程里两种灯
    互替、或型号先前已导入过，都走这条；它还绕开了「非会员厂商」付费墙。

    这不是"新建灯具"通道：不调用 ArrangementFromSpace，只走 UIA 的
    StartChangePrototype* → ExecutePrototypeChange；几何对象不动。
    """
    if scope not in ("all", "selected"):
        raise ValueError(f"scope 只能是 all/selected（收到 {scope!r}）")
    if scope == "all" and not str(source_prototype or "").strip():
        raise ValueError("scope=all 时必须给 source_prototype（要替换的旧型号名）")
    if not LUMINAIRE_PS1.exists():
        raise FileNotFoundError(f"布灯驱动脚本缺失：{LUMINAIRE_PS1}")
    ies: Optional[Path] = None
    if ies_path is not None and str(ies_path).strip():
        ies = Path(ies_path)
        if not ies.exists():
            raise FileNotFoundError(f"灯具文件不存在：{ies}")
    else:
        # 不导入也必须知道换成哪一个：没有型号名就等于没说换成什么。
        if not str(prototype_name or "").strip():
            raise ValueError(
                "replace_luminaires 未给 ies_path 时必须给 prototype_name"
                "（工程灯具目录里的目标型号名）")

    try:
        from .driver import auto_answer_save_prompt
        auto_answer_save_prompt(process_name)
    except Exception:  # pragma: no cover
        logger.debug("保存弹窗预检跳过")

    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(LUMINAIRE_PS1),
        "-IesPath", (str(ies.resolve()) if ies is not None else ""),
        "-ProcessName", process_name,
        "-Mode", "replace",
        "-Scope", scope,
    ]
    if prototype_name:
        cmd += ["-PrototypeName", prototype_name]
    if source_prototype:
        cmd += ["-SourcePrototype", source_prototype]
    if source_count:
        cmd += ["-SourceCount", str(int(source_count))]
    if source_ordinal:
        cmd += ["-SourceOrdinal", str(int(source_ordinal))]
    if assume_selected:
        cmd += ["-AssumeSelected"]

    logger.info("替换配光：%s（scope=%s source=%s target=%s）",
                ies.name if ies is not None else "(目录内已有型号)",
                scope, source_prototype, prototype_name or "(按 IES 文件名)")
    events: List[StepEvent] = []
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
            logger.warning("收到停止请求，替换配光中止（DIALux 内是半成品）")
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("替换配光输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        ev = StepEvent(
            name=name,
            title=_REPLACE_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, len(events) / len(_REPLACE_STEPS) * 100.0),
        )
        events.append(ev)
        logger.info("[%5.1f%%] %s %s%s", ev.progress, ev.title,
                    "OK" if ok else "失败", f"（{detail}）" if detail else "")
        if on_step is not None:
            on_step(ev)
        if not ok:
            break
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("替换配光驱动超时 %ds，已杀掉", timeout_s)
    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("替换配光 stderr：%s", stderr.strip()[:300])
    if cancelled:
        events.append(StepEvent("cancelled", "已停止", False,
                                "停在替换配光中途，DIALux 里是半成品",
                                events[-1].progress if events else 0.0))
    return events