"""把 IR 里的小桌面变成 DIALux 的「计算点」，只判该点照度。

为什么要这条路（2026-12-07 用户拍板，2026-12-08 真机验证）
-----------------------------------------------------------
异形桌（208 布局图左下那张 2.8×2.8 十字桌，由 4 块相同 L 形模块拼成、中间有实体隔板）
精确建面不可行：

* **多边形计算面**入口存在（``aid_NewPolygonalCalculationObject``），但顶点表
  ``PolygonPoints`` 在绘制中 ``enabled=False``：``SetValue`` 抛异常、``SetFocus`` 报
  「目标元素无法接收焦点」→ 顶点只读，只能靠画布 3D 点选，落点不可控（实测一次落在
  y=−2.1 m，房间外）。
* **按 bbox 建矩形面**每块多盖 0.57 m²（+41%），四块合计多盖 2.28 m² —— 等于半张桌
  的面积在量空气。

用户口径：小面不追求精确，放一个计算点测该点照度即可；均匀度不判；大面（会议桌）仍按
计算面判 U₀。真机实测（``docs/calc_point_automation_20261208.md``）：点放置后只有
``ObjectName`` / ``ObjectDescription`` / ``Positioning_X/Y/Z`` 五个可写字段（**没有
Rotation**），坐标能精确写回；结果面板单独一行 ``ResultsMonitorPointResult``，而
``PointUniformityAverage`` 是 ``-``（软件自己也不给点算 U₀）。同位置的矩形面 850 lx，
点 856 lx，差 0.7%。

代表点怎么取
------------
不能直接取 bbox 中心：L 形的凹角处会落在多边形外。这里先试面积重心，重心不在多边形内
就退回网格搜索（取离边界最远的内部点）。全程纯函数，可离线测。

关于「哪些家具用点」
--------------------
本模块**不自立口径**，与 ``calc_surface.py`` 一致：调用方传什么就建什么。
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

CALC_POINTS_PS1 = resource_path("src/executor/uia/calc_points.ps1")

#: 参考平面高度（GB 50034 的 0.75 m 水平面）。
DEFAULT_WORKPLANE_M = 0.75
#: 单个点的超时预算（秒）。实测 2026-12-08：约 6–8 s/点（重选类型 + 点画布 + 写 3 个
#: 字段 + 踢焦点 + 读回）。预算按「不能误杀」给，不按平均值给。
PER_POINT_TIMEOUT_S = 20
BASE_TIMEOUT_S = 60

#: 单点步骤名形如 p1/p2/...；与 plan / point-done 区分开。
_UNIT_RE = re.compile(r"^p(\d+)$")
_LINEARC_RE = re.compile(r"LINEARC_(\d+)")


def _linearc_short(name: Any) -> str:
    """`LINEARC_016_E5_3554` → `016`（与平台仓 linearc_short 同一规则）。"""
    m = _LINEARC_RE.search(str(name or ""))
    return m.group(1) if m else ""


# --------------------------------------------------------------------------
# 几何：多边形内的代表点
# --------------------------------------------------------------------------
def _open_ring(polygon: Sequence[Sequence[float]]) -> List[Tuple[float, float]]:
    pts = [(float(p[0]), float(p[1])) for p in polygon]
    if len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9:
        pts.pop()
    return pts


def point_in_polygon(x: float, y: float, polygon: Sequence[Sequence[float]]) -> bool:
    """射线法；边界点视为在内（与解析器 `_point_in_polygon` 同一判定）。"""
    pts = _open_ring(polygon)
    inside = False
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i - 1]
        x2, y2 = pts[i]
        cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
        if (abs(cross) <= 1e-9
                and min(x1, x2) - 1e-9 <= x <= max(x1, x2) + 1e-9
                and min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9):
            return True
        if (y1 > y) != (y2 > y):
            cross_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < cross_x:
                inside = not inside
    return inside


def _centroid(polygon: Sequence[Sequence[float]]) -> Tuple[float, float]:
    pts = _open_ring(polygon)
    a = 0.0
    cx = 0.0
    cy = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i - 1]
        x2, y2 = pts[i]
        cr = x1 * y2 - x2 * y1
        a += cr
        cx += (x1 + x2) * cr
        cy += (y1 + y2) * cr
    if abs(a) < 1e-12:
        return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    a *= 0.5
    return (cx / (6.0 * a), cy / (6.0 * a))


def _dist_to_edges(x: float, y: float, polygon: Sequence[Sequence[float]]) -> float:
    pts = _open_ring(polygon)
    best = float("inf")
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i - 1]
        x2, y2 = pts[i]
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy
        if seg2 <= 1e-18:
            d = math.hypot(x - x1, y - y1)
        else:
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / seg2))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
        best = min(best, d)
    return best


def interior_point(polygon: Sequence[Sequence[float]], *, grid: int = 24
                   ) -> Tuple[float, float]:
    """多边形内的代表点（米）。

    L 形/十字形这类凹多边形的 bbox 中心可能落在图形外面（凹角处），直接拿 bbox 中心
    去放计算点，点会落在空气里、读到的照度与桌面无关。所以：

    1. 先取面积重心，落在多边形内就用它（凸形状的常规情况）；
    2. 否则在 bbox 上撒网格，只留落在多边形内的候选，取**离边界最远**的那个
       （最“安全”的位置，对网格采样误差也最不敏感）。
    """
    pts = _open_ring(polygon)
    if len(pts) < 3:
        raise ValueError("多边形顶点不足 3 个，取不出代表点")

    cx, cy = _centroid(pts)
    if point_in_polygon(cx, cy, pts):
        return (cx, cy)

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise ValueError("多边形 bbox 退化，取不出代表点")

    best: Optional[Tuple[float, float]] = None
    best_d = -1.0
    for i in range(1, grid):
        for j in range(1, grid):
            x = x0 + (x1 - x0) * i / grid
            y = y0 + (y1 - y0) * j / grid
            if not point_in_polygon(x, y, pts):
                continue
            d = _dist_to_edges(x, y, pts)
            if d > best_d:
                best_d = d
                best = (x, y)

    if best is None:
        # 网格太粗、多边形特别细时兜底：取边中点里落在内部的那一个
        n = len(pts)
        for i in range(n):
            x1_, y1_ = pts[i - 1]
            x2_, y2_ = pts[i]
            mx, my = (x1_ + x2_) / 2.0, (y1_ + y2_) / 2.0
            if point_in_polygon(mx, my, pts):
                return (mx, my)
        raise ValueError("多边形内找不到代表点（网格与边中点都失败）")
    return best


# --------------------------------------------------------------------------
# IR 家具记录 → 计算点规格
# --------------------------------------------------------------------------
def point_from_furniture(rec: Dict[str, Any], *, z: Optional[float] = None
                         ) -> Dict[str, Any]:
    """一条 IR 家具记录 → 一个计算点规格（米）。

    优先用 ``polygon`` 取代表点；只有 ``bbox`` 时退回 bbox 中心（矩形家具足够）。
    """
    rid = str(rec.get("id") or "")
    poly = rec.get("polygon")
    if isinstance(poly, (list, tuple)) and len(poly) >= 3:
        x, y = interior_point(poly)
        source = "polygon"
    else:
        bbox = rec.get("bbox")
        if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
            raise ValueError(f"家具 {rid!r} 既无 polygon 也无 bbox，取不出计算点")
        x0, y0, x1, y1 = (float(v) for v in bbox)
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            raise ValueError(f"家具 {rid!r} 的 bbox 含非有限数")
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            raise ValueError(f"家具 {rid!r} 的 bbox 退化：{bbox}")
        x, y = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        source = "bbox"

    height = rec.get("height_m")
    plane_z = (float(z) if z is not None
               else float(height) if height else DEFAULT_WORKPLANE_M)

    return {
        "name": rid,
        "x": x,
        "y": y,
        "z": plane_z,
        "point_source": source,
    }


def build_point_plan(
    furniture: Iterable[Dict[str, Any]],
    *,
    exclude_ids: Optional[Iterable[str]] = None,
    exclude_reasons: Optional[Dict[str, str]] = None,
    z: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """家具清单 → (要建的点, 被跳过的 + 原因)。

    与 ``build_surface_plan`` 同一套约定：``exclude_ids`` 收 LINEARC 短号或完整 id，
    口径来自平台仓，本模块不自立判断。
    """
    want = {str(v) for v in (exclude_ids or ())}
    reasons = {str(k): str(v) for k, v in (exclude_reasons or {}).items()}
    points: List[Dict[str, Any]] = []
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
            points.append(point_from_furniture(rec, z=z))
        except ValueError as exc:
            skipped.append({"id": rid, "reason": str(exc)})
    return points, skipped


def calc_points_succeeded(events: List[StepEvent]) -> bool:
    """每个点都建成且跑到收尾步。**不接受部分成功**。"""
    if not events:
        return False
    units = [e for e in events if _UNIT_RE.match(e.name)]
    if not units or not all(e.ok for e in units):
        return False
    return any(e.name == "point-done" and e.ok for e in events)


def create_calc_points(
    points: Sequence[Dict[str, Any]],
    *,
    save: bool = True,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    timeout_s: Optional[int] = None,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """在当前 DIALux 工程里逐点放置计算点（可选保存）。

    前提：DIALux 已开着工程且已载入完毕（否则 `nav` 步失败并给出原因）。

    **不是幂等的**：重复调用会在同一位置再叠一个同名点。重复跑之前应先确认工程里
    有没有这些点（与 `place_luminaire_at` 的去重逻辑不同，这里尚未做）。
    """
    if not CALC_POINTS_PS1.exists():
        raise FileNotFoundError(f"计算点驱动脚本缺失：{CALC_POINTS_PS1}")
    if not points:
        raise ValueError("计算点清单为空：至少要一个点")

    n = len(points)
    plan = {"points": list(points)}
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    mark = tempfile.NamedTemporaryFile("w", suffix=".mark", delete=False, encoding="ascii")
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
            "-File", str(CALC_POINTS_PS1),
            "-PlanPath", str(plan_path),
            "-ProcessName", process_name,
            "-StatePath", str(mark_path),
        ]
        if target_pid and int(target_pid) > 0:
            cmd += ["-TargetPid", str(int(target_pid))]
        if save:
            cmd.append("-Save")

        budget = timeout_s or (BASE_TIMEOUT_S + PER_POINT_TIMEOUT_S * n)
        logger.info("计算点驱动启动：%d 个点（save=%s）", n, save)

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
            logger.warning("建点超预算 %ds，已终止（%s）", budget, note)

        watchdog = threading.Timer(budget, _kill_on_budget)
        watchdog.daemon = True
        watchdog.start()
        try:
            for line in proc.stdout:
                if cancel_check is not None and cancel_check():
                    proc.kill()
                    cancelled = True
                    logger.warning("收到停止请求，建点中止（工程里是半成品）")
                    break
                parsed = _parse(line)
                if parsed is None:
                    if line.strip():
                        logger.debug("建点输出（非 STEP）：%s", line.rstrip())
                    continue
                name, ok, detail = parsed
                m_unit = _UNIT_RE.match(name)
                done = sum(1 for e in events if _UNIT_RE.match(e.name))
                if m_unit:
                    progress = min(99.0, (done + 1) / max(1, n) * 100.0)
                elif name == "point-done":
                    progress = 100.0
                else:
                    progress = min(5.0, done / max(1, n) * 100.0)
                ev = StepEvent(
                    name=name,
                    title=f"放第 {m_unit.group(1)} 个计算点" if m_unit else name,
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
            logger.error("建点驱动超时 %ds（已补杀）", budget)

        if timed_out["hit"]:
            made = sum(1 for e in events if _UNIT_RE.match(e.name) and e.ok)
            where = _read_mark(mark_path, budget)
            events.append(StepEvent(
                "timeout", "建点超时", False,
                f"超时 {budget}s 已中止；{where}步骤流里建成 {made}/{n} 个点，"
                "工程里到底几个要看保存后的 .evo", 99.0))

        stderr = ""
        if proc.stderr is not None and proc.poll() is not None:
            try:
                stderr = proc.stderr.read() or ""
            except (OSError, ValueError):
                stderr = ""
        if stderr.strip():
            logger.warning("建点 stderr：%s", stderr.strip()[:300])

        if cancelled:
            events.append(StepEvent("cancelled", "已停止", False,
                                    "停在建点中途，工程里是半成品", 0.0))
        return events
    finally:
        for p in (plan_path, mark_path):
            if p is None:
                continue
            try:
                p.unlink()
            except OSError:
                pass
