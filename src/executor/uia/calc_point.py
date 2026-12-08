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

关于幂等（2026-12-08 真机）
--------------------------
结果面板里 ``ResultGroupName`` 那一行只在**本次会话算过**之后才存在：重开一个存过
结果的工程，面板是空的。所以「读到 0 个点」不是「工程里没有点」，而是「看不到」。
调用口径由调用方定，不由默认值猜：

* 本流水线刚建出来的工程 → ``dedupe=False``（没有可去的重，也避开
  ``nothing-visible`` 的坑）；
* 对既有工程重跑 → ``dedupe=True``；只有调用方**确定本次会话已经算过**，才再给
  ``allow_empty_panel=True``（这时空面板才等于真的没有点）。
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
from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

CALC_POINTS_PS1 = resource_path("src/executor/uia/calc_points.ps1")

#: 参考平面高度（GB 50034 的 0.75 m 水平面）。
DEFAULT_WORKPLANE_M = 0.75
#: 单个点的超时预算（秒）。实测 2026-12-08：约 6–8 s/点（重选类型 + 点画布 + 写 3 个
#: 字段 + 踢焦点 + 读回）。预算按「不能误杀」给，不按平均值给。
PER_POINT_TIMEOUT_S = 20
BASE_TIMEOUT_S = 60
#: 保存那一步的等待预算（秒），与 ps1 的 ``-SaveWaitMs`` 默认 8000 对齐。不预留
#: 的话，存盘慢一点就会被看门狗截成 ``timeout``，而真正的诊断（还在脏）就丢了。
SAVE_WAIT_S = 8
#: 存盘那一整段的余量：点 Save 后的固定等待 + 两轮弹窗应答 + 收尾。（与
#: ``calc_surface.BUDGET_SAVE_EXTRA_S`` 同一口径，两个驱动别各算一套。）
BUDGET_SAVE_EXTRA_S = 15

#: 单点步骤名形如 p1/p2/...；与 plan / point-done 区分开。
_UNIT_RE = re.compile(r"^p(\d+)$")
#: 计划行已在工程里、被跳过的行：p<N>-skip。既不算「放置单元」，也不能当失败。
_SKIP_RE = re.compile(r"^p(\d+)-skip$")
_MONITOR_COUNT_RE = re.compile(r"count=(\d+)")
_MONITOR_LISTS_RE = re.compile(r"lists=(\d+)")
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


def calc_point_skips(events: List[StepEvent]) -> List[StepEvent]:
    """计划里已有、被跳过的行（``p<N>-skip``）。放点通道是按名字幂等的。"""
    return [e for e in events if _SKIP_RE.match(e.name)]


def calc_points_succeeded(events: List[StepEvent]) -> bool:
    """要放的点都建成、且跑到收尾步。

    与落灯的去重**同一条规则**：没有要放的点不算失败（重跑一次，工程里已经全有，
    本来就没有活要干）；但只要计划里有点而它没落地，仍然是失败——全跳过是成功，
    部分成功不是。

    另外：``existing`` 归零失败（``-Dedupe`` 打开但看不到结果面板）一定是失败，
    哪怕步骤流里恰好没有 p<N>——那正是「不知道有没有点，所以不敢放」。
    """
    if not events:
        return False
    if any(e.name == "existing" and not e.ok for e in events):
        return False
    if not any(e.name == "point-done" and e.ok for e in events):
        return False
    units = [e for e in events if _UNIT_RE.match(e.name)]
    skips = calc_point_skips(events)
    if not units and not skips:
        return False
    if not all(e.ok for e in units):
        return False
    return all(e.ok for e in skips)


def calc_points_receipt(events: List[StepEvent]) -> Dict[str, Any]:
    """回执里的去重口径，供 ``scripts/real_action.py`` 直接并进 ``data``。

    * ``already``：计划里已在工程中、被跳过的行数（名字对齐 ``place_luminaire_at``
      的回执）；
    * ``deduped``：**这次真的读到了**结果面板（``existing`` 扫描步 ok 且找到了 List）。
      找不到面板就是 False —— 那说明去重这一轮没起作用，别假装对过账；
    * ``existing_names``：扫描时确认过的已有点名个数。

    这里**故意不叫 ``skipped``**：``real_action`` 的 ``data["skipped"]`` 是
    ``build_point_plan`` 给出的排除清单（[{id, reason}]）。同名键会被这个 dict
    覆盖成整数，排除理由就丢了——所以另起一个名字，别去动它。
    """
    units = [e for e in events if _UNIT_RE.match(e.name)]
    skips = calc_point_skips(events)
    scans = [e for e in events if e.name == "existing"]
    scanned = 0
    lists = 0
    for e in scans:
        detail = e.detail or ""
        m = _MONITOR_COUNT_RE.search(detail)
        if m:
            scanned = int(m.group(1))
        m = _MONITOR_LISTS_RE.search(detail)
        if m:
            lists = int(m.group(1))
    return {
        "created": sum(1 for e in units if e.ok),
        "failed": sum(1 for e in units if not e.ok),
        "already": len(skips),
        "deduped": bool(scans) and lists > 0 and all(e.ok for e in scans),
        "existing_names": scanned,
    }


def create_calc_points(
    points: Sequence[Dict[str, Any]],
    *,
    save: bool = True,
    dedupe: bool = False,
    allow_empty_panel: bool = False,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    timeout_s: Optional[int] = None,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """在当前 DIALux 工程里逐点放置计算点（可选保存 / 可选按名字去重）。

    前提：DIALux 已开着工程且已载入完毕（否则 `nav` 步失败并给出原因）。

    **去重默认关闭**，与真机结论对齐（2026-12-08）：结果面板里 ``ResultGroupName``
    那几行只在**本次会话算过**之后才存在，重开一个存过结果的工程，面板是空的。
    所以「读到 0 个点」不等于「工程里没有点」，而是「看不到」。

    * ``dedupe=True``：放点前读面板，只把**同时带 ``ResultsMonitorPointResult``**
      的行当成已有点（面行同名、同在面板里，不能拿名字当唯一判据），命中的计划行
      报 ``p<N>-skip`` 并跳过。一条可用点行都读不到时**不放点**，直接
      ``existing fail nothing-visible`` 并以非零退出——宁可报失败，也不叠第二套。
    * ``allow_empty_panel=True``：调用方明确知道「面板为空就是真的没有点」（例如本次
      会话刚算过），这时空面板放行。

    全部行都已存在时 ``calc_points_succeeded`` 仍返回 True——没有要放的点不是失败。
    """
    if not CALC_POINTS_PS1.exists():
        raise FileNotFoundError(f"计算点驱动脚本缺失：{CALC_POINTS_PS1}")
    if allow_empty_panel and not dedupe:
        raise ValueError(
            "allow_empty_panel 只在 dedupe=True 时有意义：没开去重就不读面板，"
            "这个开关不会让任何东西更安全")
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
        if dedupe:
            cmd.append("-Dedupe")
            if allow_empty_panel:
                cmd.append("-AllowEmptyPanel")
        if save:
            cmd.append("-Save")

        budget = timeout_s or (BASE_TIMEOUT_S + PER_POINT_TIMEOUT_S * n
                               + (SAVE_WAIT_S + BUDGET_SAVE_EXTRA_S if save else 0))
        logger.info("计算点驱动启动：%d 个点（save=%s dedupe=%s）", n, save, dedupe)

        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                **NO_WINDOW,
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
                m_skip = _SKIP_RE.match(name)
                # 跳过行也是「走完了」的行，进度按行算，否则整批跳过时进度条不动。
                done = sum(1 for e in events
                           if _UNIT_RE.match(e.name) or _SKIP_RE.match(e.name))
                if m_unit or m_skip:
                    progress = min(99.0, (done + 1) / max(1, n) * 100.0)
                elif name == "point-done":
                    progress = 100.0
                else:
                    progress = min(5.0, done / max(1, n) * 100.0)
                if m_unit:
                    title = f"放第 {m_unit.group(1)} 个计算点"
                elif m_skip:
                    title = f"第 {m_skip.group(1)} 个计算点已存在（跳过）"
                else:
                    title = name
                ev = StepEvent(
                    name=name,
                    title=title,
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
