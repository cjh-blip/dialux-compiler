"""DIALux 计算通道：点「开始计算」，等到结果面板出数。

为什么单独一条：DIALux 里没有任何独立计算的入口——``ugr`` 顺带算但只算眩光，
``export_report`` 只导出、不触发计算。没有这条，导出的报告永远是上一轮的数。

三态，不是两态（2026-11-30 实测）：
- 按钮可用 → 点下去，等结果里的 ``lx`` 值发生变化并稳定两拍；
- 按钮变灰但 `DiscardResultsButton` 可用 → **结果已经是最新的**，不是坏了，
  直接 ``calc-skip`` 收尾；
- 两者都不可用 → 才判「场景可能没有计算对象」。

等待判据不能照抄 ``ugr.ps1`` 的「必须先看到清空」：实测 208 工程重算期间
evo 一直显示旧值，那条规则会让等待烧满整个超时预算（实测 901 s 空转）。
"""
from __future__ import annotations

import logging
import subprocess
from typing import List, Optional

from src.core.env import NO_WINDOW, powershell_exe, resource_path

from .driver import StepEvent, _parse

logger = logging.getLogger(__name__)

CALC_PS1 = resource_path("src/executor/uia/calc.ps1")

_STEPS = {
    "calc-win": "找到 DIALux 窗口",
    "calc-start": "点开始计算",
    "calc-skip": "结果已是最新",
    "calc-wait": "等计算完成",
    "calc-save": "保存计算结果",
    "calc-done": "计算完成",
}


def calculate(
    *,
    process_name: str = "DIALux_x64",
    timeout_s: int = 900,
    calc_button_id: str = "",
    target_pid: int = 0,
    save_after: bool = True,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """触发一次计算并等到结果就绪。返回事件流；``calculate_succeeded`` 判成败。"""
    if not CALC_PS1.exists():
        raise FileNotFoundError(f"计算驱动脚本缺失：{CALC_PS1}")
    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(CALC_PS1),
        "-ProcessName", process_name,
        "-CalcTimeoutMs", str(int(timeout_s * 1000)),
    ]
    if calc_button_id:
        cmd += ["-CalcButtonId", calc_button_id]
    if target_pid and int(target_pid) > 0:
        cmd += ["-TargetPid", str(int(target_pid))]
    if save_after:
        cmd.append("-SaveAfter")
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            **NO_WINDOW,
        )
    except OSError as exc:
        raise RuntimeError(f"起不了计算 PowerShell 驱动：{exc}") from exc

    events: List[StepEvent] = []
    cancelled = False
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel_check is not None and cancel_check():
            proc.kill()
            cancelled = True
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("计算驱动输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        parts = line.strip().split(None, 3)
        raw_status = parts[2] if len(parts) >= 3 else ""
        is_warn = name == "calc-save" and raw_status == "warn"
        if is_warn:
            ok = True
            detail = f"warn {detail}".strip()
        event = StepEvent(
            name=name,
            title=_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, len(events) / len(_STEPS) * 100.0),
        )
        events.append(event)
        if on_step is not None:
            on_step(event)
        if not ok:
            break
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("计算驱动收尾超时，已终止")
    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("计算驱动 stderr：%s", stderr.strip()[:500])
    if cancelled:
        events.append(StepEvent(
            "cancelled", "已停止", False,
            "停在计算中途，DIALux 里可能是一份算了一半的结果",
            events[-1].progress if events else 0.0,
        ))
    return events


def calculate_succeeded(events: List[StepEvent]) -> bool:
    """跑到 ``calc-done`` 才算成功：``calc-wait`` 通过但没到 done 也是失败。"""
    return bool(events) and all(e.ok for e in events) and events[-1].name == "calc-done"
