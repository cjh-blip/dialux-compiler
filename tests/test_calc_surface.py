# -*- coding: utf-8 -*-
"""家具 bbox -> 计算面（每桌一面）的契约测试。

背景：2026-12-07 真机把「建面」通道跑通了，但那三个面是**硬编码**的 3.0x1.6
（T-A/T-B/T-C），只能证明机制通，不能证明算的是图纸上的桌子。这一步补的是
「图纸里这间房有几张桌、每张多大」-> 计算面。

这里钉三件事：
1. bbox -> 位置/尺寸 的换算（含 z 取桌面高度、Rotation_X 必须是 0）；
2. 采纳口径由调用方给（exclude_ids），本模块不自立判断；
3. 斜放（rotation != 0）必须明确拒绝，不做轴对齐近似——近似会把面积和位置一起弄错。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.executor.uia.calc_surface import (
    CALC_PS1,
    DEFAULT_WORKPLANE_M,
    _UNIT_RE,
    build_surface_plan,
    calc_surfaces_succeeded,
    create_calc_surfaces,
    surface_from_furniture,
)
from src.executor.uia.driver import StepEvent

REPO = Path(__file__).resolve().parent.parent


def _rec(id_="LINEARC_022_E6_3CD9", bbox=(3.9, 4.65, 9.2, 6.95),
         h=0.75, rot=0.0):
    return {"id": id_, "bbox": list(bbox), "height_m": h, "rotation": rot}


# ---------------------------------------------------------------- 换算

def test_bbox_becomes_centre_and_size() -> None:
    s = surface_from_furniture(_rec())
    assert s["x"] == pytest.approx((3.9 + 9.2) / 2)
    assert s["y"] == pytest.approx((4.65 + 6.95) / 2)
    assert s["sx"] == pytest.approx(5.3)
    assert s["sy"] == pytest.approx(2.3)
    assert s["z"] == pytest.approx(0.75)


def test_rotation_is_zero_because_90_stands_the_plane_up() -> None:
    """实测：Rotation_X=90 或留空，面都是竖的；只有 0 是水平。

    判据在 .evo 的 CoordSys3D（水平 = 法向 (0,0,1)），不是读数。
    """
    s = surface_from_furniture(_rec())
    assert s["rx"] == 0.0 and s["ry"] == 0.0 and s["rz"] == 0.0


def test_height_defaults_to_workplane_when_missing() -> None:
    rec = _rec()
    rec.pop("height_m")
    assert surface_from_furniture(rec)["z"] == pytest.approx(DEFAULT_WORKPLANE_M)


def test_explicit_workplane_overrides_furniture_height() -> None:
    s = surface_from_furniture(_rec(h=0.9), z=0.75)
    assert s["z"] == pytest.approx(0.75)


@pytest.mark.parametrize("rot", [30.0, -12.5, 90.0])
def test_tilted_furniture_is_refused_not_approximated(rot: float) -> None:
    """斜放的桌子用轴对齐 bbox 建面，面积偏大、位置也偏——必须明说做不到。"""
    with pytest.raises(ValueError, match="rotation"):
        surface_from_furniture(_rec(rot=rot))


@pytest.mark.parametrize("bbox", [(1.0, 2.0, 1.0, 3.0), (2.0, 2.0, 1.0, 1.0)])
def test_degenerate_bbox_is_refused(bbox) -> None:
    with pytest.raises(ValueError, match="退化"):
        surface_from_furniture(_rec(bbox=bbox))


def test_missing_bbox_is_refused() -> None:
    with pytest.raises(ValueError, match="缺 bbox"):
        surface_from_furniture({"id": "x"})


# ---------------------------------------------------------------- 采纳口径

def test_exclude_ids_accepts_short_and_full_id() -> None:
    rows = [_rec("LINEARC_016_E5_3554", bbox=(5.1, 6.6, 7.6, 7.05)),
            _rec("LINEARC_022_E6_3CD9")]
    surfaces, skipped = build_surface_plan(rows, exclude_ids={"016"})
    assert [s["name"] for s in surfaces] == ["LINEARC_022_E6_3CD9"]
    assert skipped == [{"id": "LINEARC_016_E5_3554", "reason": "excluded"}]

    surfaces, skipped = build_surface_plan(rows, exclude_ids={"LINEARC_016_E5_3554"})
    assert len(surfaces) == 1


def test_no_exclude_list_means_build_everything() -> None:
    """本模块不自立口径：不给 exclude_ids 就全建，不偷偷按面积筛桌子。"""
    rows = [_rec("LINEARC_024_E5_3DDB", bbox=(3.3, 5.8, 3.9, 7.0)),   # 0.60x1.20
            _rec()]
    surfaces, skipped = build_surface_plan(rows)
    assert len(surfaces) == 2 and skipped == []


def test_thin_panel_is_kept_and_flagged_not_dropped() -> None:
    """图纸上画了就要建：7 cm x 188 cm 的薄板照建，只打 thin 标记。

    2026-12-07 用户点名 LINEARC_039 之后改的口径。原实现按「短边<10cm」直接丢，
    那等于解析器替图纸决定「这块不存在」——越权了。
    """
    rows = [_rec("LINEARC_039_E4_4CD7", bbox=(11.4973, 0.909, 11.5673, 2.791))]
    surfaces, skipped = build_surface_plan(rows)
    assert len(surfaces) == 1 and skipped == []
    s = surfaces[0]
    assert s["thin"] is True
    assert s["sx"] == pytest.approx(0.07, abs=1e-6)
    assert s["sy"] == pytest.approx(1.882, abs=1e-6)


def test_normal_table_is_not_flagged_thin() -> None:
    s = surface_from_furniture(_rec())
    assert s["thin"] is False


def test_dropping_thin_is_opt_in_and_says_why() -> None:
    """要丢也行，但必须是调用方明确要求，且原因写清楚。"""
    rows = [_rec("LINEARC_039_E4_4CD7", bbox=(11.4973, 0.909, 11.5673, 2.791))]
    surfaces, skipped = build_surface_plan(rows, drop_thin=True)
    assert surfaces == []
    assert skipped[0]["id"] == "LINEARC_039_E4_4CD7"
    assert "调用方要求丢弃" in skipped[0]["reason"]


# ---------------------------------------------------------------- STEP 契约

def _ev(name: str, ok: bool = True) -> StepEvent:
    return StepEvent(name=name, title=name, ok=ok, detail="", progress=0.0)


def test_succeeded_needs_every_surface_and_done_step() -> None:
    assert calc_surfaces_succeeded([_ev("plan"), _ev("c1"), _ev("c2"),
                                   _ev("surface-done")]) is True
    assert calc_surfaces_succeeded([_ev("c1"), _ev("c2", ok=False),
                                    _ev("surface-done")]) is False
    assert calc_surfaces_succeeded([_ev("c1"), _ev("c2")]) is False
    assert calc_surfaces_succeeded([]) is False


def test_retry_steps_are_not_counted_as_surfaces() -> None:
    """c1-retry 只是「这次点到的不是新对象」，不能当成建成了一个面。"""
    events = [_ev("c1-retry"), _ev("c1"), _ev("surface-done")]
    units = [e for e in events if _UNIT_RE.match(e.name)]
    assert [e.name for e in units] == ["c1"]


def test_empty_plan_is_refused_before_starting_powershell(monkeypatch) -> None:
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不该启动 PowerShell")

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(ValueError, match="为空"):
        create_calc_surfaces([])
    assert called["n"] == 0


def test_ps1_exists_is_ascii_and_declares_params() -> None:
    """PS 5.1 按 GBK 读无 BOM 的 .ps1，中文注释会炸括号。"""
    assert CALC_PS1.is_file(), f"驱动脚本缺失：{CALC_PS1}"
    bad = [i for i, b in enumerate(CALC_PS1.read_bytes()) if b >= 128]
    assert not bad, f"含 {len(bad)} 个非 ASCII 字节，首个在偏移 {bad[0]}"
    src = CALC_PS1.read_text(encoding="utf-8")
    for name in ("$PlanPath", "$ProcessName", "$Save", "$StatePath"):
        assert name in src, f"驱动脚本缺参数 {name}"


def test_ps1_writes_rotation_and_checks_new_object() -> None:
    """两个真机坑的静态钉子：RX 必须写 0；建面前必须确认是新对象。"""
    src = CALC_PS1.read_text(encoding="utf-8")
    assert "'Rotation_X'" in src or '"Rotation_X"' in src, "必须取 Rotation_X 控件"
    assert "'0.000'" in src, "必须显式写 Rotation_X=0"
    assert "no-new-object" in src, "必须确认点出来的是新对象"
    assert src.index("no-new-object") < src.index(".write"), "先验证新对象，再写值"


def test_plan_json_is_what_python_writes(monkeypatch, tmp_path) -> None:
    """写进临时 JSON 的面必须与传入一致，且用完删除。"""
    seen: dict = {}

    class _FakeProc:
        stdout = iter(["STEP plan ok count=1\n", "STEP c1 ok\n",
                       "STEP surface-done ok created=1/1\n"])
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
    surfaces = [{"name": "T", "x": 1.0, "y": 2.0, "z": 0.75,
                 "sx": 1.4, "sy": 0.75, "rx": 0.0, "ry": 0.0, "rz": 0.0}]
    events = create_calc_surfaces(surfaces, save=True)

    assert seen["plan"]["surfaces"] == surfaces
    assert "-Save" in seen["cmd"]
    assert not seen["path"].exists(), "临时文件用完要删"
    assert calc_surfaces_succeeded(events) is True


def test_real_action_registers_calc_surfaces() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "real_action_probe_cs", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "calc_surfaces" in mod.ACTIONS
