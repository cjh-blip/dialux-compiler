"""弧采样与平面面片：2026-12-07 那张十字桌的两个真 bug。

背景（实测，208 布局图）
------------------------
1. `arc_to_points` 把「270° → 0°」直接相减成 −270°，于是跨 0° 的弧被采成长弧，
   顶点绕到圆心另一侧。桌面四角各有 r=0.85 的凹弧，只有这条跨 0° 的出错，
   结果**第四块桌面永远合不上**，还拼出一个 3.66 m²、跑到房间外的怪环。
2. `extract_rings_from_line_arc`（DFS）返回它第一次撞上的闭合路径；区域被内部线
   分隔时会「绕外圈 + 沿内线走回来」，面积正负抵消成 0。面遍历不会。
"""
from __future__ import annotations

import math

import ezdxf

from src.parser._chain import (
    arc_to_points,
    extract_faces_from_line_arc,
    extract_rings_from_line_arc,
    polygon_area,
)

# 208 布局图里那张 2.8×2.8 十字桌的原始几何（米，四条凹弧挂在四角）
TABLE_LINES = [
    ((2.19, 0.67), (1.09, 0.67)),
    ((1.09, 3.47), (2.19, 3.47)),
    ((3.04, 2.62), (3.04, 1.52)),
    ((0.24, 2.62), (0.24, 1.52)),
    ((3.04, 2.07), (0.24, 2.07)),
    ((1.64, 3.47), (1.64, 0.67)),
]
# (center, radius, start_deg, end_deg) —— 注意 3F1 跨 0°：270 → 0
TABLE_ARCS = [
    ((0.24, 3.47), 0.85, 270.0, 0.0),
    ((3.04, 3.47), 0.85, 180.0, 270.0),
    ((0.24, 0.67), 0.85, 0.0, 90.0),
    ((3.04, 0.67), 0.85, 90.0, 180.0),
]
S = 1000.0  # 米 → 绘图单位（mm）


def _table_doc():
    doc = ezdxf.new()
    msp = doc.modelspace()
    for (x0, y0), (x1, y1) in TABLE_LINES:
        msp.add_line((x0 * S, y0 * S), (x1 * S, y1 * S), dxfattribs={"layer": "0"})
    for (cx, cy), r, a0, a1 in TABLE_ARCS:
        msp.add_arc((cx * S, cy * S), r * S, a0, a1, dxfattribs={"layer": "0"})
    return doc


# ---------- 弧采样 ----------
def test_arc_across_zero_is_the_short_90_degree_sweep():
    """270° → 0° 是 90° 的弧，不是 270° 的长弧。"""
    pts = arc_to_points((0.0, 0.0), 1.0, 270.0, 0.0, chord_height_mm=0.1)
    assert pts, "弧没采出点"
    # 90° 弧上每个点都落在第四象限（x>=0, y<=0），半径恒为 1
    for x, y in pts:
        assert x >= -1e-6 and y <= 1e-6, f"点 ({x:.3f},{y:.3f}) 跑出第四象限，说明采成了长弧"
        assert math.isclose(math.hypot(x, y), 1.0, abs_tol=1e-6)
    # 端点对得上：270° = (0,-1)，0° = (1,0)
    assert math.isclose(pts[0][0], 0.0, abs_tol=1e-6) and math.isclose(pts[0][1], -1.0, abs_tol=1e-6)
    assert math.isclose(pts[-1][0], 1.0, abs_tol=1e-6) and math.isclose(pts[-1][1], 0.0, abs_tol=1e-6)


def test_arc_plain_angles_stay_counter_clockwise():
    pts = arc_to_points((0.0, 0.0), 1.0, 0.0, 90.0, chord_height_mm=0.1)
    assert math.isclose(pts[0][0], 1.0, abs_tol=1e-6)
    assert math.isclose(pts[-1][1], 1.0, abs_tol=1e-6)
    assert any(y > 0 for _, y in pts)


# ---------- 面遍历 ----------
def test_faces_of_the_pinwheel_table_are_four_modules_inside_the_table():
    """十字桌必须给出 4 个面，且没有面跑到桌面 bbox 外面。"""
    faces = extract_faces_from_line_arc(_table_doc(), {"0"}, join_tolerance_mm=0.5)
    assert len(faces) == 4, f"应得 4 块模块，实得 {len(faces)}"

    for poly, _note, _r in faces:
        xs = [p[0] / S for p in poly]
        ys = [p[1] / S for p in poly]
        assert 0.24 - 1e-3 <= min(xs) and max(xs) <= 3.04 + 1e-3, f"面跑出桌面 x 范围：{min(xs):.2f}..{max(xs):.2f}"
        assert 0.67 - 1e-3 <= min(ys) and max(ys) <= 3.47 + 1e-3, f"面跑出桌面 y 范围：{min(ys):.2f}..{max(ys):.2f}"

    areas = sorted(polygon_area(p) / (S * S) for p, _n, _r in faces)
    for a in areas:
        assert math.isclose(a, 1.3945, rel_tol=0.02), f"模块面积 {a:.3f} m² 不像 1.39"


def test_faces_of_a_rectangle_with_a_divider_are_the_two_halves():
    """被内部线分隔的矩形：面遍历给两半，DFS 给一个面积抵消成 0 的环。"""
    doc = ezdxf.new()
    msp = doc.modelspace()
    for (x0, y0), (x1, y1) in [((0, 0), (2000, 0)), ((2000, 0), (2000, 3000)),
                               ((2000, 3000), (0, 3000)), ((0, 3000), (0, 0)),
                               ((800, 0), (800, 3000))]:
        msp.add_line((x0, y0), (x1, y1), dxfattribs={"layer": "0"})

    faces = extract_faces_from_line_arc(doc, {"0"}, join_tolerance_mm=0.5)
    assert len(faces) == 2
    assert sorted(round(polygon_area(p) / 1e6, 3) for p, _n, _r in faces) == [2.4, 3.6]

    rings = extract_rings_from_line_arc(doc, {"0"}, 0.5, 1.0)
    areas = sorted(round(polygon_area(p) / 1e6, 3) for p, _n, _r in rings)
    # 记录旧行为的毛病：DFS 会额外给出一条「外轮廓 + 内线来回」的併合环（面积 6.0，
    # 等于整块矩形），而面遍历只给真正的两块。併合环拿去建面就会盖住空气。
    assert 6.0 in areas, f"DFS 没产生併合环，行为变了：{areas}"
    assert 2.4 in areas and 3.6 in areas


def test_faces_of_a_plain_rectangle_is_one():
    doc = ezdxf.new()
    msp = doc.modelspace()
    for (x0, y0), (x1, y1) in [((0, 0), (2000, 0)), ((2000, 0), (2000, 3000)),
                               ((2000, 3000), (0, 3000)), ((0, 3000), (0, 0))]:
        msp.add_line((x0, y0), (x1, y1), dxfattribs={"layer": "0"})
    faces = extract_faces_from_line_arc(doc, {"0"}, join_tolerance_mm=0.5)
    assert len(faces) == 1
    assert math.isclose(polygon_area(faces[0][0]), 6e6, rel_tol=1e-9)


def test_face_of_a_stub_dead_end_keeps_full_area():
    """内部线是死路（没接到对面）时，面仍然是整块，面积不受影响。"""
    doc = ezdxf.new()
    msp = doc.modelspace()
    for (x0, y0), (x1, y1) in [((0, 0), (2000, 0)), ((2000, 0), (2000, 3000)),
                               ((2000, 3000), (0, 3000)), ((0, 3000), (0, 0)),
                               ((800, 0), (800, 1500))]:
        msp.add_line((x0, y0), (x1, y1), dxfattribs={"layer": "0"})
    faces = extract_faces_from_line_arc(doc, {"0"}, join_tolerance_mm=0.5)
    assert len(faces) == 1
    assert math.isclose(polygon_area(faces[0][0]), 6e6, rel_tol=1e-9)


# ---------- 量化边界翻转（2026-12-08，208 真实坐标的浮点噪声） ----------

#: 十字桌在真实 DXF 里的原始坐标（cm，含浮点噪声）。注意 218.9999999999999 /
#: 303.9999999999999 这类值：四舍五入到 2 mm 网格时，219.0 落在格点 220、
#: 218.9999… 落在格点 218 —— 本应重合的两点被拆开，拓扑断开。
TABLE_LINES_NOISY_CM = [
    ((24.00000000000006, 262.0), (24.00000000000006, 262.0)),
    ((109.0000000000001, 347.0), (109.0000000000001, 347.0)),
    ((109.0000000000001, 347.0), (218.9999999999999, 347.0)),
    ((303.9999999999999, 262.0), (303.9999999999998, 152.0)),
    ((218.9999999999999, 67.00000000000007), (109.0, 67.00000000000006)),
    ((24.00000000000001, 262.0), (24.00000000000001, 152.0)),
    ((303.9999999999999, 207.0), (24.0, 207.0)),
    ((164.0, 347.0), (164.0, 67.00000000000006)),
]
TABLE_ARCS_NOISY_CM = [
    (24.0000000000001, 346.9999999999999, 84.99999999999994, 269.9999999999999, 3.83e-14),
    (303.9999999999999, 346.9999999999999, 84.99999999999994, 180.0, 270.0),
    (24.0000000000001, 67.00000000000006, 84.99999999999994, 0.0, 90.00000000000006),
    (303.9999999999999, 67.00000000000006, 84.99999999999994, 90.00000000000001, 180.0),
]


def _noisy_table_doc():
    doc = ezdxf.new()
    msp = doc.modelspace()
    for (x0, y0), (x1, y1) in TABLE_LINES_NOISY_CM:
        msp.add_line((x0, y0), (x1, y1), dxfattribs={"layer": "0"})
    for cx, cy, r, a0, a1 in TABLE_ARCS_NOISY_CM:
        msp.add_arc((cx, cy), r, a0, a1, dxfattribs={"layer": "0"})
    return doc


def test_noisy_table_keeps_four_faces_at_2mm_tolerance():
    """量化边界翻转回归：容差 2.0 mm 下十字桌也必须是 4 个面。

    修复前：右上角的线端 218.9999999999999 与弧端 219.0 被四舍五入拆到 218/220
    两个格点 → 该角断开 → 4 个面塌成 1 个（真实 208 因此只认到 1/4 张桌）。
    修法：_build_edges 建边前先做端点聚类（距离 ≤ tol 并进同一格点）。
    """
    for tol in (0.5, 2.0):
        faces = extract_faces_from_line_arc(_noisy_table_doc(), {"0"},
                                            join_tolerance_mm=tol)
        assert len(faces) == 4, f"tol={tol} 下面数 {len(faces)}，期望 4"
        areas = sorted(round(polygon_area(p) / 1e4, 3) for p, _n, _r in faces)
        for a in areas:
            assert math.isclose(a, 1.394, rel_tol=0.01), f"模块面积 {a} ≠ 1.394：{areas}"


def test_noisy_table_rings_are_not_degenerate_at_2mm_tolerance():
    """同一回归的另一半：DFS 拼环在 2.0 mm 下也不能只吐 0 面积退化环。"""
    rings = extract_rings_from_line_arc(_noisy_table_doc(), {"0"}, 2.0, 4.0)
    areas = sorted(round(polygon_area(p) / 1e4, 3) for p, _n, _r in rings)
    assert any(math.isclose(a, 1.394, rel_tol=0.01) for a in areas), \
        f"拼环里没有 1.394 m² 的模块环：{areas}"
