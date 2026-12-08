"""产品级 UGR 计算通道：计算点 + UGR 度量 + 步进/视角范围 → 计算 → 读回。

2026-10-08 真机手工探测（计算元件 → 计算点 + UGR 开关 + 步进/视角范围 →
CalculationButtonStart → 结果面板 16.2，单次约 45 s）的固化形态。
契约与 ``luminaire.py`` 一致：调用方给参数，本模块起 ``ugr.ps1``，
逐行解析 ``STEP`` 事件并把 ``ugr-read`` 的面板文本还原成结构化结果。

用法::

    from src.executor.uia.ugr import measure_ugr
    result = measure_ugr(point=(4.785, 5.5, 1.2))
    if result.ok:
        print(result.ugr_max)   # 16.2

依赖: ``ugr.ps1``（纯 ASCII，PowerShell UIA 驱动）。点坐标给空则复用
工程中已有的计算点（调用方负责它已被选中）。
"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .driver import StepEvent, _parse
from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

UGR_PS1 = resource_path("src/executor/uia/ugr.ps1")

# 与 ugr.ps1 的 Emit 一一对应。权重平均：每步都是秒级 UI 操作。
_UGR_STEPS = {
    "ugr-tool": "进入计算元件工具",
    "ugr-point": "放置/选定计算点",
    "ugr-metric": "打开 UGR 度量",
    "ugr-params": "写入步进与视角范围",
    "ugr-calc": "触发计算并等待完成",
    "ugr-read": "读回 UGR 结果",
    "ugr-done": "完成",
}

_ESC_RE = re.compile(r"\\u([0-9A-Fa-f]{4})")
# 面板文本里取「最大值」：中文「最大 16.2」/ 英文 "Maximum 16.2"
_MAX_RE = re.compile(r"(?:最大|Maximum)\D{0,8}?(\d+(?:\.\d+)?)", re.IGNORECASE)
# 兜底：取文本里第一个一位整数+小数形式（同受下方区间护栏约束）
_NUM_RE = re.compile(r"\b(\d{1,2}\.\d)\b")
# 合理区间护栏（2026-10-21 第六批，第五枪 ugr_max=1.0 误锚后定）：
#   下限 5：拦『最大』锚误中标签值（1.0 实测在案）与均匀度类 0.x 读数；
#   四枪实测有限 RUG 为 12.7/16.2/29.2/29.3/28.9，全在 5 以上；
#   上限 50：按统筹口径；>30 饱和在面板里是 `> 30` 文本，本就不进抽取。
#   区间外→跳过继续找，全部不中→None（未取证优于错值）。
#   ※不硬编码任何实测值；待 panel_text 原文 fixture 回传后再校。
_UGR_MIN, _UGR_MAX = 5.0, 50.0
# ugr-read 的 detail 尾部：target=19.0 step=15 from=0 to=360
_TAIL_RE = re.compile(
    r"target=(?P<target>-?\d+(?:\.\d+)?)\s+step=(?P<step>-?\d+(?:\.\d+)?)"
    r"\s+from=(?P<frm>-?\d+(?:\.\d+)?)\s+to=(?P<to>-?\d+(?:\.\d+)?)"
)


def _unescape(text: str) -> str:
    """把 ugr.ps1 的 ``\\uXXXX`` 转义还原为原文。"""
    return _ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


# 结构排除（2026-10-21 第七批，第六枪原文 fixture `tests/fixtures/
# e5_p5_panel_text.txt` 锁死）：上枪 ugr_max=1.0 的精确路径＝表头段
# `… | 最小 | 1/1 | 最大 | 1/1 | …` 被 _MAX_RE 从「最大」后吸走 `1`。
# 排除全用结构记号（页码记号 1/1、列名组 实际/目标/平均/最小、
# target 词），**不含任何实测数值**；目标值（`目标 <= 19.0`）按
# 「值紧邻结构词」排除。哨兵：1/1 窗口 ±24/8，列名紧邻前缀。
_HDR_PAGE = "1/1"
_VALUE_BARRIER = re.compile(r"(实际|目标|平均|最小|[Tt]arget)\s*(?:[<>≤≥]=?\s*)?$")


def _structurally_excluded(text: str, val_start: int) -> bool:
    """该候选值位置是否落在表头段/目标值语境（结构判定，不碰数值）。"""
    lo = max(0, val_start - 24)
    if _HDR_PAGE in text[lo:val_start + 8]:
        return True
    return _VALUE_BARRIER.search(text[lo:val_start]) is not None


def _extract_ugr(text: str) -> Optional[float]:
    """从面板文本抽 UGR/RUG：双路候选 → 结构排除 → 区间 → **取 max**。

    第七批（第六枪原文 fixture 落袋后）：
    - 新形态（结果监控平铺文本）：RUG 有限值以裸“一位小数”出现在
      ResultMonitorItem 序列（29.2/29.3/28.9；均匀度恒两位小数、
      饱和行 `> 30` 无小数、页码 `1/1` 无小数——均由结构区分）；
    - 旧形态（10-08 报表/面板）：`最大 16.2` / `Maximum 12.7` 锚保留；
    - **ugr_max = 全部有限候选的 max（本样本＝29.3）**，区间 [5,50]
      照第六批口径，全不中返回 None（未取证优于错值）；
    - 表头段与目标值由 ``_structurally_excluded`` 挡在候选外。
    """
    cands = []
    for m in _MAX_RE.finditer(text):
        if _structurally_excluded(text, m.start(1)):
            continue
        cands.append(float(m.group(1)))
    for m in _NUM_RE.finditer(text):
        if _structurally_excluded(text, m.start(1)):
            continue
        cands.append(float(m.group(1)))
    vals = [v for v in cands if _UGR_MIN <= v <= _UGR_MAX]
    return max(vals) if vals else None


@dataclass
class UgrResult:
    """一次 UGR 度量的结果；``events`` 与 StepEvent 契约一致。"""

    events: List[StepEvent] = field(default_factory=list)
    panel_text: str = ""
    ugr_max: Optional[float] = None
    target: Optional[float] = None
    step_deg: Optional[float] = None
    range_from: Optional[float] = None
    range_to: Optional[float] = None
    calc_sec: Optional[int] = None

    @property
    def ok(self) -> bool:
        return (
            bool(self.events)
            and all(e.ok for e in self.events)
            and self.events[-1].name == "ugr-done"
        )

    def to_json(self) -> dict:
        """结果包友好的 JSON（字段名与 29 页报表文本层对齐）。"""
        return {
            "ugr_max": self.ugr_max,
            "target": self.target,
            "step_deg": self.step_deg,
            "range_from": self.range_from,
            "range_to": self.range_to,
            "calc_sec": self.calc_sec,
            "panel_text": self.panel_text,
        }


def measure_ugr(
    *,
    point: Optional[Tuple[float, float, float]] = None,
    step_deg: float = 15.0,
    range_from: float = 0.0,
    range_to: float = 360.0,
    target: float = 19.0,
    process_name: str = "DIALux_x64",
    timeout_s: int = 120,
    calc_timeout_s: int = 300,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
    **id_overrides: str,
) -> UgrResult:
    """在当前 DIALux 工程里做一次 UGR 度量并读回最大值。

    参数:
        point: 计算点世界坐标 ``(x, y, z)``；``None`` 表示复用工程里已有的
            计算点（调用方负责它已选中）。
        step_deg / range_from / range_to: 视角评估参数（默认 15° / 0-360°）。
        target: 目标眩光上限（仅随结果回传，供报告标注）。
        id_overrides: 逃生舱——``ugr_check_id`` / ``step_id`` / ``range_from_id``
            / ``range_to_id`` / ``result_id`` / ``calc_button_id``，用于钉死
            DIALux 未文档化的控件 AutomationId（参见 ugr.ps1 头部说明；
            键名一律 snake_case，与 real_action 摊 kwargs 的口径一致）。
        cancel_check: 每读一行调用，返回 True 时中止（停在步与步之间）。

    返回: ``UgrResult``；``result.ok`` 判断是否跑完，``result.events`` 看逐步状态。
    抛 FileNotFoundError 当 ``ugr.ps1`` 缺失；RuntimeError 当 PowerShell 起不来。
    """
    if not UGR_PS1.exists():
        raise FileNotFoundError(f"UGR 驱动脚本缺失：{UGR_PS1}")

    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(UGR_PS1),
        "-StepDeg", str(step_deg),
        "-RangeFromDeg", str(range_from),
        "-RangeToDeg", str(range_to),
        "-Target", str(target),
        "-ProcessName", process_name,
        "-CalcTimeoutMs", str(int(calc_timeout_s * 1000)),
    ]
    if point is not None:
        cmd += ["-PointX", str(point[0]), "-PointY", str(point[1]), "-PointZ", str(point[2])]
    for key, flag in (
        ("ugr_check_id", "-UgrCheckId"),
        ("step_id", "-StepId"),
        ("range_from_id", "-RangeFromId"),
        ("range_to_id", "-RangeToId"),
        ("result_id", "-ResultId"),
        ("calc_button_id", "-CalcButtonId"),
    ):
        val = id_overrides.get(key)
        if val:
            cmd += [flag, str(val)]

    logger.info(
        "UGR 驱动启动：%s step=%s range=%s-%s",
        "new point" if point else "existing point",
        step_deg,
        range_from,
        range_to,
    )

    result = UgrResult()
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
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
            logger.warning("收到停止请求，UGR 度量中止（DIALux 内是半成品）")
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("UGR 输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        ev = StepEvent(
            name=name,
            title=_UGR_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, len(result.events) / len(_UGR_STEPS) * 100.0),
        )
        result.events.append(ev)
        logger.info(
            "[%5.1f%%] %s %s%s",
            ev.progress,
            ev.title,
            "OK" if ok else "失败",
            f"（{detail}）" if detail else "",
        )
        if on_step is not None:
            on_step(ev)
        if name == "ugr-calc" and ok:
            m = re.search(r"sec=(\d+)", detail)
            if m:
                result.calc_sec = int(m.group(1))
        if name == "ugr-read":
            _absorb_read(result, detail)
        if not ok:
            break

    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("UGR 驱动超时 %ds，已杀掉", timeout_s)
    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("UGR stderr：%s", stderr.strip()[:300])
    if cancelled:
        result.events.append(
            StepEvent(
                "cancelled",
                "已停止",
                False,
                "停在 UGR 度量中途，DIALux 里是半成品",
                result.events[-1].progress if result.events else 0.0,
            )
        )
    return result


def _absorb_read(result: UgrResult, detail: str) -> None:
    """把 ugr-read 的 detail 拆成面板文本 + 参数（文本是 \\uXXXX 转义）。"""
    body = detail
    if body.startswith("text="):
        body = body[len("text="):]
    tail_m = _TAIL_RE.search(body)
    if tail_m:
        head = body[: tail_m.start()]
        result.target = float(tail_m.group("target"))
        result.step_deg = float(tail_m.group("step"))
        result.range_from = float(tail_m.group("frm"))
        result.range_to = float(tail_m.group("to"))
    else:
        head = body
    result.panel_text = _unescape(head).strip()
    result.ugr_max = _extract_ugr(result.panel_text)
