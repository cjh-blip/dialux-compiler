"""读回 `.evo` 校验落灯结果：把「我以为落对了」变成「文件里确实对」。

为什么需要这一层
----------------
落灯动作返回的是**步骤回执**（每一步 ok），但回执不等于结果：

* 2026-11-25 真机撞到 `$save` 与 `[switch]$Save` 重名，四盏灯全部报 ok、
  回执 `ok=true`，**工程却没落盘**，解包后 delta=0；
* 同一轮还把 `plan` / `place-done` 误判成落灯步。

两次都是"回执全绿、结果为零"。所以判成败必须回到文件本身。

两条容易踩的坐标陷阱
--------------------
1. **局部 vs 绝对**：`.evo` 里灯具的 `CoordSys3D` 有两种含义。
   落在**网格排布**（`LuminaireArrangement`）里的灯具，其坐标是**相对排布原点**
   的偏移；绝对位置 = 排布原点 + 局部偏移。DIALux 不存显式的父子链接，
   本模块按"局部坐标是否落在该排布的网格节点上"判定归属。
   直接拿局部坐标当绝对坐标，会得出"28 盏灯全在原点附近"的错误结论
   （2026-11-25 就是这么误判了"DIALux 重定位房间"）。
2. **Z 的含义**：208 工程原有 28 盏的局部 z 是 `0`，而排布原点 z 是 `4` ——
   加完才是吊顶高度。只看局部 z 会以为灯具在地面。

用法::

    from src.executor.evo_inspect import inspect_evo, match_positions
    got = inspect_evo("probe.evo")           # 全部灯具的绝对坐标
    report = match_positions(got, expected)  # 与图纸坐标逐位比对
    assert report["ok"], report["missing"]
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "inspect_evo",
    "luminaires",
    "arrangements",
    "room_contours",
    "match_positions",
]

_NUM = r"([-\d.eE+]+)"
#: 网格节点匹配容差（米）。节点间距通常 1~4 m，0.02 足够宽松又不会误配。
_GRID_TOL = 0.02


def _load_objects(evo_path: str | Path) -> Dict[int, str]:
    with zipfile.ZipFile(evo_path) as z:
        raw = z.read("Project/ProjectData/ProjectData.dat")
    # latin-1 是"字节到字符"的无损映射，避免 UTF-8 解码在二进制段报错
    txt = raw.decode("latin-1")
    return {int(m.group(1)): m.group(2).strip()
            for m in re.finditer(r"^#(\d+) = (.*)$", txt, re.M)}


def _coord_sys(body: str) -> Optional[Dict[str, Any]]:
    m = re.match(
        rf"CoordSys3D \(\({_NUM}, {_NUM}, {_NUM}\), \(([^)]*)\), \(([^)]*)\), \(([^)]*)\)",
        body)
    if not m:
        return None
    return {
        "origin": (float(m.group(1)), float(m.group(2)), float(m.group(3))),
        "axis_x": tuple(float(v) for v in m.group(4).split(",")),
        "axis_y": tuple(float(v) for v in m.group(5).split(",")),
        "axis_z": tuple(float(v) for v in m.group(6).split(",")),
    }


def arrangements(evo_path: str | Path) -> List[Dict[str, Any]]:
    """每个灯具网格排布的原点与网格参数。

    `grid` 为 ``{cols, rows, span_x, span_y}``；`span` 是**总跨度**不是间距
    （208 实测：4 列跨度 10.008 → 间距 3.336，与图纸一致）。
    """
    objs = _load_objects(evo_path)
    out: List[Dict[str, Any]] = []
    for oid, body in objs.items():
        if not body.startswith("LuminaireArrangement ("):
            continue
        refs = [int(x) for x in re.findall(r"#(\d+)", body)]
        origin = None
        for r in refs:
            cs = _coord_sys(objs.get(r, ""))
            if cs is not None:
                origin = cs
                break
        grid = None
        for r in refs:
            rep = objs.get(r, "")
            if "InstanceGeometricRepresentation" not in rep:
                continue
            for sub in re.findall(r"#(\d+)", rep):
                fb = objs.get(int(sub), "")
                if fb.startswith("FieldArrangementRepresentationData"):
                    g = re.search(rf", (\d+), (\d+), \({_NUM}, {_NUM}\)", fb)
                    if g:
                        grid = {"cols": int(g.group(1)), "rows": int(g.group(2)),
                                "span_x": float(g.group(3)),
                                "span_y": float(g.group(4))}
        out.append({"id": oid, "origin": origin, "grid": grid})
    return out


def _grid_points(arr: Dict[str, Any]) -> List[Tuple[float, float]]:
    """网格各节点的局部坐标（居中锚定，等距）。"""
    g = arr.get("grid")
    if not g or g["cols"] < 1 or g["rows"] < 1:
        return []
    xs = ([0.0] if g["cols"] == 1 else
          [-g["span_x"] / 2 + i * g["span_x"] / (g["cols"] - 1)
           for i in range(g["cols"])])
    ys = ([0.0] if g["rows"] == 1 else
          [-g["span_y"] / 2 + j * g["span_y"] / (g["rows"] - 1)
           for j in range(g["rows"])])
    return [(x, y) for y in ys for x in xs]


def _find_parent(local: Tuple[float, float, float],
                 arrs: Sequence[Dict[str, Any]]) -> Optional[int]:
    """局部坐标落在哪个排布的网格节点上。

    局限（已在调用方文档写明）：若某个**独立**灯具恰好落在网格节点上会被误判。
    208 实测图纸坐标与网格节点不相交，故当前无歧义；换项目时
    ``match_positions`` 的断言仍然有效，因为它比的是绝对坐标。
    """
    for a in arrs:
        for gx, gy in _grid_points(a):
            if abs(local[0] - gx) <= _GRID_TOL and abs(local[1] - gy) <= _GRID_TOL:
                return a["id"]
    return None


def luminaires(evo_path: str | Path) -> List[Dict[str, Any]]:
    """每个灯具的**绝对**坐标（已叠加所在网格排布的原点）。"""
    objs = _load_objects(evo_path)
    arrs = [a for a in arrangements(evo_path) if a["origin"] is not None]
    origin_of = {a["id"]: a["origin"]["origin"] for a in arrs}

    rows: List[Dict[str, Any]] = []
    for oid, body in objs.items():
        if not body.startswith("LuminaireElement ("):
            continue
        m = re.match(
            r"LuminaireElement \(\d+, '[^']*', \(([^)]*)\), #(\d+), #(\d+), #(\d+)", body)
        if not m:
            continue
        cs = _coord_sys(objs.get(int(m.group(2)), ""))
        if cs is None:
            continue
        local = cs["origin"]
        parent = _find_parent(local, arrs)
        if parent is None:
            absolute = local
        else:
            o = origin_of[parent]
            absolute = (o[0] + local[0], o[1] + local[1], o[2] + local[2])
        rows.append({
            "element": oid,
            "local": local,
            "absolute": absolute,
            "arrangement": parent,
            "axis_x": cs["axis_x"],
            "axis_y": cs["axis_y"],
        })
    return rows


def room_contours(evo_path: str | Path) -> List[List[Tuple[float, float]]]:
    """房间轮廓（内轮廓 + 外墙皮各一条）。坐标与 STF 写入值逐位相同。"""
    objs = _load_objects(evo_path)
    out: List[List[Tuple[float, float]]] = []
    for _oid, body in objs.items():
        if not body.startswith("StoreyContourRepresentationData"):
            continue
        pts = [(float(a), float(b))
               for a, b in re.findall(rf"\({_NUM}, {_NUM}\)", body)]
        if len(pts) >= 3:
            out.append(pts)
    return out


def inspect_evo(evo_path: str | Path) -> Dict[str, Any]:
    """一次拿到灯具绝对坐标 + 房间轮廓。"""
    return {
        "luminaires": luminaires(evo_path),
        "contours": room_contours(evo_path),
        "arrangements": arrangements(evo_path),
    }


def _key(p: Iterable[float], nd: int = 4) -> Tuple[float, ...]:
    return tuple(round(float(v), nd) for v in p)


def match_positions(got: Sequence[Dict[str, Any]],
                    expected: Iterable[Iterable[float]],
                    *, nd: int = 4,
                    multiplicity: int = 1) -> Dict[str, Any]:
    """把实测绝对坐标与期望坐标逐位比对。

    ``multiplicity`` 是"每个期望位置应当有几盏"。默认 1；
    在已含旧灯的项目上追加落灯时按实际倍数给（例如 208 原有 28 盏时传 2）。

    **不接受"差不多"**：默认 4 位小数（0.1 mm）。这是刻意的——落灯的价值
    就在逐位保真，放宽到厘米级就失去了"这是图纸方案"的意义。
    """
    from collections import Counter

    want = Counter(_key(p, nd) for p in expected)
    have = Counter(_key(r["absolute"], nd) for r in got)

    missing = []
    for k, n in want.items():
        need = n * multiplicity
        if have.get(k, 0) < need:
            missing.append({"position": k, "want": need, "got": have.get(k, 0)})
    extra = [{"position": k, "count": n}
             for k, n in have.items() if k not in want]
    return {
        "ok": not missing and not extra,
        "expected_positions": len(want),
        "multiplicity": multiplicity,
        "actual_luminaires": len(got),
        "missing": sorted(missing, key=lambda r: r["position"]),
        "extra": sorted(extra, key=lambda r: r["position"]),
    }
