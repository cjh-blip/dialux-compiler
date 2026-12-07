# -*- coding: utf-8 -*-
"""追加：排除理由要能说清「柜/架」与「白板」的差别（2026-12-07）。"""
from __future__ import annotations

import pytest

from src.executor.uia.calc_surface import build_surface_plan


def _rec(id_, bbox):
    return {"id": id_, "bbox": list(bbox), "height_m": 0.75, "rotation": 0.0}


def test_exclude_reason_is_carried_through_not_flattened() -> None:
    """只写 excluded 分不出「桌面照度不适用」和「根本不是桌面」。

    039 = 7cm x 188cm 薄板，人工确认是白板；白板要测也该是板面垂直照度。
    回执里必须能读到「白板」这个理由，否则下游无法解释为什么少一块。
    """
    rows = [_rec("LINEARC_039_E4_4CD7", (11.4973, 0.909, 11.5673, 2.791)),
            _rec("LINEARC_022_E6_3CD9", (3.9, 4.65, 9.2, 6.95))]
    surfaces, skipped = build_surface_plan(
        rows,
        exclude_ids={"039"},
        exclude_reasons={"039": "白板（无需测照度）"},
    )
    assert [s["name"] for s in surfaces] == ["LINEARC_022_E6_3CD9"]
    assert skipped == [{"id": "LINEARC_039_E4_4CD7",
                        "reason": "白板（无需测照度）"}]


def test_reason_lookup_accepts_full_id_too() -> None:
    rows = [_rec("LINEARC_039_E4_4CD7", (11.4973, 0.909, 11.5673, 2.791))]
    _, skipped = build_surface_plan(
        rows, exclude_ids={"LINEARC_039_E4_4CD7"},
        exclude_reasons={"LINEARC_039_E4_4CD7": "白板"})
    assert skipped[0]["reason"] == "白板"


def test_missing_reason_falls_back_to_excluded() -> None:
    rows = [_rec("LINEARC_001_E4_2DCB", (11.45, 4.28, 11.9, 5.28))]
    _, skipped = build_surface_plan(rows, exclude_ids={"001"})
    assert skipped[0]["reason"] == "excluded"


def test_whiteboard_geometry_would_have_been_a_tiny_plane() -> None:
    """留着不排除会怎样：一块 0.07 x 1.88 的水平面——量出来的是「墙边一条线」，
    不是任何人的工作面。这就是必须排除的物理理由，不只是分类偏好。
    """
    rows = [_rec("LINEARC_039_E4_4CD7", (11.4973, 0.909, 11.5673, 2.791))]
    surfaces, skipped = build_surface_plan(rows)
    assert len(surfaces) == 1
    s = surfaces[0]
    assert s["sx"] == pytest.approx(0.07, abs=1e-9)
    assert s["thin"] is True, "不排除时必须打 thin，否则下游会把它当桌面计入"
