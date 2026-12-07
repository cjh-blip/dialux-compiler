"""把 IR 里的家具（桌子）变成 DIALux 的「每桌一个计算面」。

为什么单独一个模块
------------------
2026-12-07 真机已经把通道打通了（`scripts/probe_calc_surface.ps1`）：
放置时点一次画布 → 之后 Positioning_*/Size_*/Rotation_*/ObjectName 全部可数值写入
→ 结果面板里每个面独立一行、独立 Ē 与 U₀。但那一版是**硬编码三张桌子**
（T-A/T-B/T-C，3.0×1.6 是随手编的），只能证明「机制通」，不能证明「算的是图纸上那几张桌」。

本模块补的就是这一步：IR 家具记录带有 `bbox` 与 `height_m`，换算成计算面就是

    Positioning_X = (x0 + x1) / 2      Size_X = x1 - x0
    Positioning_Y = (y0 + y1) / 2      Size_Y = y1 - y0
    Positioning_Z = height_m（桌面，默认 0.75）
    Rotation_X    = 0    ← 必须写！见下

两条踩过的坑，别再犯
--------------------
1. **`Rotation_X` 必须写 0**，不写会让面立起来。判据不是读数而是保存后 `.evo` 里
   `CalculationGridSurface` 的 `CoordSys3D`：水平 = 法向 (0,0,±1)。写 90 也是竖的。
   （旧文档「90 = 水平」是错的，2026-12-07 晚已更正。）
2. **每次放置前要重新选「计算面」类型**，**每次点击画布要换位置**：三次点同一点时，
   第二次只是把第一个面重新选中，于是「三个只落成一个」。

关于「哪些家具算桌子」
----------------------
本模块**不自立口径**。哪几件采纳是产品判断，权威在平台仓
`optiflow/plan_summary.py` 的 `EXCLUDED_LINEARC`（排柜/架）。调用方把
`exclude_ids` 传进来即可；不传就全建，并如实记 log。

用法::

    from src.executor.uia.calc_surface import build_surface_plan, create_calc_surfaces
    surfaces, skipped = build_surface_plan(furniture, exclude_ids={"001", "016"})
    events = create_calc_surfaces(surfaces, save=True)
    ok = calc_surfaces_succeeded(events)
"""
from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .driver import StepEvent, _parse
from .place_at import _read_mark, _terminate_tree
from src.core.env import powershell_exe, resource_path

logger = logging.getLogger(__name__)

CALC_PS1 = resource_path("src/executor/uia/calc_surfaces.ps1")

#: 桌面高度缺省值（GB 50034 参考平面 = 0.75 m 水平面）。
DEFAULT_WORKPLANE_M = 0.75
#: 短边低于这个值就**标记** thin（不当桌子用），但**不丢弃**。
#: 2026-12-07 的教训：原先这里直接丢，等于替图纸做判断。
#: 实测 LINEARC_039 是 7 cm × 188 cm 的薄板（离右墙 33 cm），图纸上确实存在；
#: 它该不该参与「桌面照度达标」是产品判断，不是解析器能删掉的东西。
#: 所以：照建、照算、在回执里打 thin 标记，下游自己决定要不要计入合规。
THIN_SIDE_M = 0.10
#: 单个面的超时预算（秒）。**实测 2026-12-07：约 20 s/面**（每面都要重选类型 +
#: 点画布 + 写 6 个字段 + 踢焦点 + 读回，另有 1.6 s 类型等待）。早先按 15 s 估，
#: 12 个面刚好卡在预算边上被看门狗截断——预算不是「平均耗时」，是「不能误杀」。
PER_SURFACE_TIMEOUT_S = 30
BASE_TIMEOUT_S = 90

#: 单面步骤名形如 c1/c2/...；与 plan / surface-done 区分开。
_UNIT_RE = re.compile(r"^c(\d+)$")


def _linearc_short(name: Any) -> str:
    """`LINEARC_016_E5_3554` → `016`（与平台仓 linearc_short 同一规则）。"""
    m = re.search(r"LINEARC_(\d+)", str(name or ""))
    return m.group(1) if m else ""


def surface_from_furniture(rec: Dict[str, Any], *,
                           z: Optional[float] = None) -> Dict[str, Any]:
    """一条 IR 家具记录 → 一个计算面规格（米）。

    只用轴对齐 `bbox`：`rotation` 非 0 时 bbox 会比实物大、位置也对不上，
    那种情形应改用 `polygon` 建多边形面（本模块暂不支持，会明确报出来，不静默近似）。
    """
    bbox = rec.get("bbox")
    if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
        raise ValueError(f"家具 {rec.get('id')!r} 缺 bbox（需 [x0, y0, x1, y1]）")
    x0, y0, x1, y1 = (float(v) for v in bbox)
    for v in (x0, y0, x1, y1):
        if not math.isfinite(v):
            raise ValueError(f"家具 {rec.get('id')!r} 的 bbox 含非有限数")
    sx, sy = x1 - x0, y1 - y0
    if sx <= 0 or sy <= 0:
        raise ValueError(f"家具 {rec.get('id')!r} 的 bbox 退化：{bbox}")

    rot = float(rec.get("rotation") or 0.0)
    if abs(rot) > 1e-6:
        raise ValueError(
            f"家具 {rec.get('id')!r} rotation={rot} 非 0；轴对齐 bbox 不再代表实物，"
            "要算它须改用 polygon 建多边形计算面")

    height = rec.get("height_m")
    plane_z = (float(z) if z is not None
               else float(height) if height else DEFAULT_WORKPLANE_M)

    return {
        "name": str(rec.get("id") or ""),
        "x": (x0 + x1) / 2.0,
        "y": (y0 + y1) / 2.0,
        "z": plane_z,
        "sx": sx,
        "sy": sy,
        "rx": 0.0, "ry": 0.0, "rz": 0.0,
        # 薄板标记：照建照算，但下游据此决定要不要把它算进「桌面达标」。
        "thin": min(sx, sy) < THIN_SIDE_M,
    }


def build_surface_plan(
    furniture: Iterable[Dict[str, Any]],
    *,
    exclude_ids: Optional[Iterable[str]] = None,
    exclude_reasons: Optional[Dict[str, str]] = None,
    drop_thin: bool = False,
    z: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """家具清单 → (要建的面, 被跳过的 + 原因)。

    ``exclude_ids`` 收 LINEARC 短号（``"016"``）或完整 id 都行；口径来自平台仓，
    本模块不自立判断。

    ``exclude_reasons`` 给每件被排除的东西一句人话理由（``{"039": "白板"}``）。
    只写 ``excluded`` 是没用的——「柜/架」和「白板」在产品上是两回事：
    前者桌面照度不适用，后者要的是板面**垂直**照度，压根不是同一路量测。

    **默认不因为「窄」丢弃**（``drop_thin=False``）：图纸上画了的东西就要建、要算，
    窄不窄是产品判断。薄板会被打上 ``thin=True``，下游据此决定要不要计入合规。
    只有两类会进 ``skipped``：调用方明确排除的，以及几何本身没法建面的
    （bbox 退化、斜放、字段缺失）——那些是「做不了」，不是「不想要」。
    """
    want = {str(v) for v in (exclude_ids or ())}
    reasons = {str(k): str(v) for k, v in (exclude_reasons or {}).items()}
    surfaces: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for rec in furniture:
        if not isinstance(rec, dict):
            raise ValueError(f"家具记录不是对象：{type(rec).__name__}")
        rid = str(rec.get("id") or "")
        short = _linearc_short(rid)
        if want and (rid in want or short in want):
            skipped.append({"id": rid,
                            "reason": reasons.get(rid) or reasons.get(short) or "excluded"})
            continue
        try:
            surf = surface_from_furniture(rec, z=z)
        except ValueError as exc:
            skipped.append({"id": rid, "reason": str(exc)})
            continue
        if surf["thin"] and drop_thin:
            skipped.append({"id": rid, "reason": f"thin<{THIN_SIDE_M}（调用方要求丢弃）"})
            continue
        surfaces.append(surf)
    return surfaces, skipped


def calc_surfaces_succeeded(events: List[StepEvent]) -> bool:
    """每个面都建成且跑到收尾步。**不接受部分成功**。"""
    if not events:
        return False
    units = [e for e in events if _UNIT_RE.match(e.name)]
    if not units or not all(e.ok for e in units):
        return False
    return any(e.name == "surface-done" and e.ok for e in events)


def create_calc_surfaces(
    surfaces: Sequence[Dict[str, Any]],
    *,
    save: bool = True,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    timeout_s: Optional[int] = None,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """在当前 DIALux 工程里逐面创建计算面（每桌一面），可选保存。

    前提：DIALux 已开着工程且已载入完毕（否则 `nav` 步失败并给出原因）。
    """
    if not CALC_PS1.exists():
        raise FileNotFoundError(f"计算面驱动脚本缺失：{CALC_PS1}")
    if not surfaces:
        raise ValueError("计算面清单为空：至少要一个面")

    n = len(surfaces)
    plan = {"surfaces": list(surfaces)}
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                      encoding="utf-8")
    mark = tempfile.NamedTemporaryFile("w", suffix=".mark", delete=False,
                                       encoding="ascii")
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
            "-File", str(CALC_PS1),
            "-PlanPath", str(plan_path),
            "-ProcessName", process_name,
            "-StatePath", str(mark_path),
        ]
        if target_pid and int(target_pid) > 0:
            cmd += ["-TargetPid", str(int(target_pid))]
        if save:
            cmd.append("-Save")

        budget = timeout_s or (BASE_TIMEOUT_S + PER_SURFACE_TIMEOUT_S * n)
        logger.info("计算面驱动启动：%d 个面（save=%s）", n, save)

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

        def _kill_on_budget() -> None:
            timed_out["hit"] = True
            note = _terminate_tree(proc)
            logger.warning("建面超预算 %ds，已终止（%s）", budget, note)

        watchdog = threading.Timer(budget, _kill_on_budget)
        watchdog.daemon = True
        watchdog.start()
        try:
            for line in proc.stdout:
                if cancel_check is not None and cancel_check():
                    proc.kill()
                    cancelled = True
                    logger.warning("收到停止请求，建面中止（工程里是半成品）")
                    break
                parsed = _parse(line)
                if parsed is None:
                    if line.strip():
                        logger.debug("建面输出（非 STEP）：%s", line.rstrip())
                    continue
                name, ok, detail = parsed
                m_unit = _UNIT_RE.match(name)
                done = sum(1 for e in events if _UNIT_RE.match(e.name))
                if m_unit:
                    progress = min(99.0, (done + 1) / max(1, n) * 100.0)
                elif name == "surface-done":
                    progress = 100.0
                else:
                    progress = min(5.0, done / max(1, n) * 100.0)
                ev = StepEvent(
                    name=name,
                    title=f"建第 {m_unit.group(1)} 个计算面" if m_unit else name,
                    ok=ok, detail=detail, progress=progress,
                )
                events.append(ev)
                logger.info("[%5.1f%%] %s %s%s", ev.progress, ev.title,
                            "OK" if ok else "失败", f"（{detail}）" if detail else "")
                if on_step is not None:
                    on_step(ev)
        finally:
            watchdog.cancel()

        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_tree(proc)
            logger.error("建面驱动超时 %ds（已补杀）", budget)

        if timed_out["hit"]:
            made = sum(1 for e in events if _UNIT_RE.match(e.name) and e.ok)
            where = _read_mark(mark_path, budget)
            events.append(StepEvent(
                "timeout", "建面超时", False,
                f"超时 {budget}s 已中止；{where}步骤流里建成 {made}/{n} 个面，"
                "工程里到底几个要看保存后的 .evo", 99.0))

        stderr = ""
        if proc.stderr is not None and proc.poll() is not None:
            try:
                stderr = proc.stderr.read() or ""
            except (OSError, ValueError):
                stderr = ""
        if stderr.strip():
            logger.warning("建面 stderr：%s", stderr.strip()[:300])

        if cancelled:
            events.append(StepEvent("cancelled", "已停止", False,
                                    "停在建面中途，工程里是半成品", 0.0))
        return events
    finally:
        for p in (plan_path, mark_path):
            if p is None:
                continue
            try:
                p.unlink()
            except OSError:
                pass
