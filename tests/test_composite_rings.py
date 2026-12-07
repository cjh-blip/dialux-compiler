"""併合环剔除：大环面积 ≈ 所含小环之和 → 它只是外轮廓，不是一件家具。"""
from __future__ import annotations

from src.parser.dxf import Room, _drop_composite_rings


def _rect(rid, x0, y0, x1, y1):
    return Room(id=rid, name=rid, layer="LINE+ARC",
                polygon=[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]])


def test_composite_ring_loses_to_its_two_halves():
    whole = _rect("WHOLE", 0, 0, 2, 3)          # 6 m² = 3 + 3
    left = _rect("LEFT", 0, 0, 1, 3)
    right = _rect("RIGHT", 1, 0, 2, 3)
    items = [(whole, 6.0, (0, 0, 2, 3)),
             (left, 3.0, (0, 0, 1, 3)),
             (right, 3.0, (1, 0, 2, 3))]
    assert [r.id for r, _a, _b in _drop_composite_rings(items)] == ["LEFT", "RIGHT"]


def test_big_and_small_furniture_are_both_kept():
    """一大一小（桌 + 桌上小柜）不满足「面积 = 小环之和」，两个都要留。"""
    desk = _rect("DESK", 0, 0, 2, 1)            # 2 m²
    box = _rect("BOX", 0.2, 0.2, 0.6, 0.6)      # 0.16 m²
    items = [(desk, 2.0, (0, 0, 2, 1)), (box, 0.16, (0.2, 0.2, 0.6, 0.6))]
    assert {r.id for r, _a, _b in _drop_composite_rings(items)} == {"DESK", "BOX"}


def test_single_child_is_not_a_composite():
    """只含 1 个小环、面积又不相等 → 不是併合环（可能是「桌子上的桌面」）。"""
    outer = _rect("OUTER", 0, 0, 2, 3)
    inner = _rect("INNER", 0.5, 0.5, 1.5, 2.5)
    items = [(outer, 6.0, (0, 0, 2, 3)), (inner, 2.0, (0.5, 0.5, 1.5, 2.5))]
    assert {r.id for r, _a, _b in _drop_composite_rings(items)} == {"OUTER", "INNER"}
