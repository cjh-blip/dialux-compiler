"""计算点通道：代表点几何 + 计划换算 + 驱动契约。

背景见 `docs/calc_point_automation_20261208.md`：异形小桌面不建精确计算面，改放一个
计算点、只判该点照度、不判 U₀（用户 2026-12-07 拍板）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from src.executor.uia.calc_point import (
    CALC_POINTS_PS1,
    DEFAULT_WORKPLANE_M,
    _UNIT_RE,
    build_point_plan,
    calc_points_succeeded,
    create_calc_points,
    interior_point,
    point_from_furniture,
    point_in_polygon,
)
from src.executor.uia.driver import StepEvent

REPO = Path(__file__).resolve().parents[1]

#: 一条直角 L（宽 1、臂长 3）：bbox 中心 (1.5,1.5) 明确落在图形外。
L_SHAPE = [[0, 0], [3, 0], [3, 1], [1, 1], [1, 3], [0, 3], [0, 0]]
RECT = [[0, 0], [2, 0], [2, 4], [0, 4], [0, 0]]


def _ev(name, ok=True, detail=""):
    return StepEvent(name, name, ok, detail, 0.0)


# ---------- 代表点 ----------
def test_convex_rectangle_uses_its_centroid():
    x, y = interior_point(RECT)
    assert math.isclose(x, 1.0, abs_tol=1e-9)
    assert math.isclose(y, 2.0, abs_tol=1e-9)


def test_l_shape_point_is_inside_the_polygon():
    """L 形的 bbox 中心 (1.5,1.5) 在图形外，直接拿它放点会量到空气。"""
    assert point_in_polygon(1.5, 1.5, L_SHAPE) is False
    x, y = interior_point(L_SHAPE)
    assert point_in_polygon(x, y, L_SHAPE) is True


def test_l_shape_point_keeps_clear_of_the_edges():
    x, y = interior_point(L_SHAPE)
    # 落在臂宽 1 m 的图形里，离边界至少有 0.2 m，不是贴着角走
    assert 0.2 < min(x, y) or 0.2 < min(x, y - 1) or 0.2 < min(x - 1, y)


def test_point_in_polygon_treats_boundary_as_inside():
    assert point_in_polygon(0.0, 0.0, RECT) is True
    assert point_in_polygon(1.0, 4.0, RECT) is True


# ---------- 家具记录 → 点 ----------
def test_point_prefers_polygon_over_bbox():
    rec = {"id": "LINEARC_026_E10_3FF4", "polygon": L_SHAPE,
           "bbox": [0, 0, 3, 3], "height_m": 0.75}
    p = point_from_furniture(rec)
    assert p["point_source"] == "polygon"
    assert point_in_polygon(p["x"], p["y"], L_SHAPE) is True
    assert p["z"] == pytest.approx(0.75)
    assert p["name"] == "LINEARC_026_E10_3FF4"


def test_point_falls_back_to_bbox_centre():
    rec = {"id": "X", "bbox": [0.0, 0.0, 2.0, 4.0]}
    p = point_from_furniture(rec)
    assert p["point_source"] == "bbox"
    assert (p["x"], p["y"]) == pytest.approx((1.0, 2.0))
    assert p["z"] == pytest.approx(DEFAULT_WORKPLANE_M)


def test_point_honours_explicit_workplane_and_height():
    rec = {"id": "X", "bbox": [0.0, 0.0, 1.0, 1.0], "height_m": 0.9}
    assert point_from_furniture(rec)["z"] == pytest.approx(0.9)
    assert point_from_furniture(rec, z=0.75)["z"] == pytest.approx(0.75)


def test_point_refuses_degenerate_bbox():
    with pytest.raises(ValueError, match="退化"):
        point_from_furniture({"id": "X", "bbox": [1.0, 1.0, 1.0, 2.0]})


# ---------- 计划 ----------
def test_build_plan_excludes_with_reason():
    furn = [{"id": "LINEARC_001_A", "bbox": [0, 0, 1, 1]},
            {"id": "LINEARC_039_E4_4CD7", "bbox": [0, 0, 0.07, 1.88]}]
    points, skipped = build_point_plan(
        furn, exclude_ids={"039"}, exclude_reasons={"039": "白板（不测照度）"})
    assert [p["name"] for p in points] == ["LINEARC_001_A"]
    assert skipped == [{"id": "LINEARC_039_E4_4CD7", "reason": "白板（不测照度）"}]


def test_build_plan_skips_what_it_cannot_place():
    furn = [{"id": "BAD", "bbox": [0, 0, 0, 0]}]
    points, skipped = build_point_plan(furn)
    assert points == []
    assert skipped and "退化" in skipped[0]["reason"]


# ---------- 成功判定 ----------
def test_success_needs_every_point_and_the_done_step():
    assert calc_points_succeeded(
        [_ev("plan"), _ev("p1"), _ev("p2"), _ev("point-done")]) is True
    assert calc_points_succeeded(
        [_ev("p1"), _ev("p2", ok=False), _ev("point-done", ok=False)]) is False
    assert calc_points_succeeded([_ev("p1"), _ev("p2")]) is False
    assert calc_points_succeeded([]) is False


def test_retry_steps_are_not_counted_as_points():
    events = [_ev("p1-retry"), _ev("p1"), _ev("point-done")]
    units = [e for e in events if _UNIT_RE.match(e.name)]
    assert [e.name for e in units] == ["p1"]


# ---------- 驱动脚本契约 ----------
def test_empty_plan_is_refused_before_starting_powershell(monkeypatch):
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不该启动 PowerShell")

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(ValueError, match="为空"):
        create_calc_points([])
    assert called["n"] == 0


def test_ps1_exists_is_ascii_and_declares_params():
    """PS 5.1 按 GBK 读无 BOM 的 .ps1，中文注释会炸括号。"""
    assert CALC_POINTS_PS1.is_file(), f"驱动脚本缺失：{CALC_POINTS_PS1}"
    bad = [i for i, b in enumerate(CALC_POINTS_PS1.read_bytes()) if b >= 128]
    assert not bad, f"含 {len(bad)} 个非 ASCII 字节，首个在偏移 {bad[0]}"
    src = CALC_POINTS_PS1.read_text(encoding="utf-8")
    for name in ("$PlanPath", "$ProcessName", "$Save", "$StatePath"):
        assert name in src, f"驱动脚本缺参数 {name}"


def test_ps1_writes_position_and_never_rotation():
    """点是三个坐标、没有朝向：真机确认只有 Positioning_X/Y/Z 可写。

    若有人照抄 calc_surfaces.ps1 把 Rotation_X 也写进来，这一步会拦下：点没有这个
    控件，写了只会让每一点都报 controls-missing。
    """
    src = CALC_POINTS_PS1.read_text(encoding="utf-8")
    for ctrl in ("'Positioning_X'", "'Positioning_Y'", "'Positioning_Z'"):
        assert ctrl in src, f"缺坐标控件 {ctrl}"
    assert "Rotation_X" not in src, "计算点没有 Rotation_X 控件，不该写"
    assert "no-new-object" in src, "必须确认点出来的是新对象"
    assert src.index("no-new-object") < src.index(".write"), "先验证新对象，再写值"


def test_ps1_maximises_a_stub_frame_before_clicking():
    """WMI 起的实例窗口只有 160x28；画布点击是相对这个矩形取的比例。"""
    src = CALC_POINTS_PS1.read_text(encoding="utf-8")
    assert "MoveWindow" in src, "窗口过小时要摆正，否则点击全落在工具栏上"


def test_plan_json_is_what_python_writes(monkeypatch):
    seen: dict = {}

    class _FakeProc:
        stdout = iter(["STEP plan ok count=1\n", "STEP p1 ok\n",
                       "STEP point-done ok created=1/1\n"])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        plan_path = Path(cmd[cmd.index("-PlanPath") + 1])
        seen["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        seen["path"] = plan_path
        seen["cmd"] = cmd
        return _FakeProc()

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    points = [{"name": "T-026-A", "x": 2.34, "y": 1.37, "z": 0.75,
               "point_source": "polygon"}]
    events = create_calc_points(points, save=True)

    assert seen["plan"]["points"] == points
    assert "-Save" in seen["cmd"]
    assert not seen["path"].exists(), "临时文件用完要删"
    assert calc_points_succeeded(events) is True
    assert seen["cmd"][seen["cmd"].index("-File") + 1].endswith("calc_points.ps1")


def test_real_action_registers_calc_points():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "real_action_probe_cp", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "calc_points" in mod.ACTIONS
