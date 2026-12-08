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
    BASE_TIMEOUT_S,
    BUDGET_SAVE_EXTRA_S,
    CALC_PS1,
    DEFAULT_WORKPLANE_M,
    PER_SURFACE_TIMEOUT_S,
    PLACE_BUTTON_RECT,
    PLACE_BUTTON_VERIFIED,
    SAVE_WAIT_S,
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
    assert seen["plan"]["place_button"] == PLACE_BUTTON_VERIFIED, \
        "默认按钮要写进 plan，回执才看得出这次用哪个"
    assert "aid_NewPointCalculationObject" in seen["cmd"], "默认必须还是验证过的那个按钮"
    assert "-Save" in seen["cmd"]
    assert not seen["path"].exists(), "临时文件用完要删"
    assert calc_surfaces_succeeded(events) is True


# ---------------------------------------------------------------- 放置按钮

def _fake_popen_capture(seen: dict):
    class _FakeProc:
        stdout = iter(["STEP plan ok count=1 place=x\n", "STEP c1 ok\n",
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
        seen["cmd"] = list(cmd)
        return _FakeProc()

    return fake_popen


_ONE_SURFACE = [{"name": "T", "x": 1.0, "y": 2.0, "z": 0.75,
                 "sx": 1.4, "sy": 0.75, "rx": 0.0, "ry": 0.0, "rz": 0.0}]


def test_place_button_default_is_the_verified_generic_key() -> None:
    """两个 id 都真实存在，默认只许是真的那个。

    2026-12-07 真机跑通的是「置入计算元件」（通用放置键）：选中「计算面」类型后
    点它 + 点一次画布，落下来的是矩形面，尺寸靠数值写回。语义更准的
    「绘制矩形计算元件」**没跑过**——是否只要一次点击、是否接受数值尺寸写回都不知道，
    所以默认不许换。
    """
    import inspect

    sig = inspect.signature(create_calc_surfaces)
    assert sig.parameters["place_button"].default == PLACE_BUTTON_VERIFIED
    assert PLACE_BUTTON_VERIFIED == "aid_NewPointCalculationObject"
    assert PLACE_BUTTON_RECT == "aid_NewRectCalculationObject"

    ps1 = CALC_PS1.read_text(encoding="utf-8")
    assert f"[string]$PlaceButton = '{PLACE_BUTTON_VERIFIED}'" in ps1, \
        "PS 侧默认值必须与 Python 一致"
    assert f"[string]$PlaceButton = '{PLACE_BUTTON_RECT}'" not in ps1, \
        "未验证的矩形键不能成为驱动脚本的默认值"
    assert "ById $PlaceButton" in ps1, "放置必须走参数，不能写死按钮 id"


def test_explicit_place_button_reaches_plan_and_command_line(monkeypatch) -> None:
    """换按钮是显式选择：必须能传到 PS，且回执里看得见用的是哪个。"""
    seen: dict = {}
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", _fake_popen_capture(seen))
    events = create_calc_surfaces(_ONE_SURFACE, place_button=PLACE_BUTTON_RECT,
                                  save=False)
    assert seen["plan"]["place_button"] == PLACE_BUTTON_RECT
    assert seen["cmd"][seen["cmd"].index("-PlaceButton") + 1] == PLACE_BUTTON_RECT
    assert "-Save" not in seen["cmd"]
    assert calc_surfaces_succeeded(events) is True


def test_empty_place_button_is_refused_before_starting_powershell(monkeypatch) -> None:
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不该启动 PowerShell")

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(ValueError, match="place_button"):
        create_calc_surfaces(_ONE_SURFACE, place_button="   ")
    assert called["n"] == 0


def test_save_is_judged_by_the_dirty_star_not_by_dialogs() -> None:
    """2026-12-07：答弹窗抢了时序，文件已写却报 save fail。

    判据换成窗口标题里的 '*':有星=没存,星没了=存好。表盘(标题)才是事实,
    弹窗只是猜测。Save 按钮缺失仍然算失败。
    """
    src = CALC_PS1.read_text(encoding="utf-8")
    assert "GetWindowTextW" in src, "标题要现读（UIA 缓存的是开机时的值）"
    assert "TestTitleDirty" in src and "'*'" in src, "脏标记判据必须在脚本里"
    assert "star-cleared" in src, "星消失要报 save ok detail=star-cleared"
    assert "still-dirty" in src, "星还在要报失败，不能报成功"
    assert "title-unreadable" in src
    assert "ById 'Save'" in src and "save-button-missing" in src, \
        "Save 按钮缺失仍然要报失败"
    block = src[src.index("Mark 'save.button'"):]
    assert block.index("ById 'Save'") < block.index("'star-cleared'"), \
        "判定要在点 Save 之后"


def test_save_wait_is_bounded_by_wall_clock_not_by_rounds() -> None:
    """不许用固定轮数等星号消失，也不许把总等待放到几十秒。

    每轮要答弹窗：无弹窗约 3 s，InformationBox 反复弹出约 9 s。固定 20 轮能跑到
    180 s，超过 Python 的预算——看门狗先把子进程杀了，回执只剩 `timeout`，真正想报的
    `still-dirty` 反而丢了。所以：一个总预算参数（墙钟）、每轮先读标题、脏了才答弹窗。
    """
    src = CALC_PS1.read_text(encoding="utf-8")
    assert f"[int]$SaveWaitMs = {SAVE_WAIT_S * 1000}" in src
    assert SAVE_WAIT_S <= 8, "总等待压在 8 s 内，否则慢存盘会撞看门狗"
    assert "Diagnostics.Stopwatch" in src, "等待要按墙钟算"
    assert "$k -lt 20" not in src, "固定轮数已废弃"
    save_at = src.index("Mark 'save.wait-clear'")
    assert src.index("$title = FrameTitle", save_at) < src.index("AnswerDialogs", save_at), \
        "每轮先读标题（便宜），标题还脏才去答弹窗"


def test_invoke_exception_is_not_its_own_verdict() -> None:
    """2026-12-07 那个假失败就是这一条：Invoke 抛异常时文件其实已经写进去了。

    抛异常不是判决——异常文本并进 still-dirty，让标题说话。否则 Job 2 想杀的
    东西原封不动留在代码里。注意措辞用 `invoke-threw`：`invoke-error` 是那条被删掉的
    判决名，verifier 会 grep 它。
    """
    src = CALC_PS1.read_text(encoding="utf-8")
    assert "'fail' ('invoke-error:" not in src, "不许把 Invoke 异常当独立判决"
    assert "invoke-error" not in src, "那条判决的名字也不许残留"
    assert "$saveErr" in src
    block = src[src.index("Mark 'save.button'"):]
    assert block.index("$saveErr") < block.index("$title = FrameTitle"), \
        "异常先收着，随后照旧读标题"
    assert block.index("$saveErr") < block.index("still-dirty"), \
        "异常文本并进 still-dirty，而不是另立一条失败"
    assert "invoke-threw" in src


def test_no_pre_save_title_claim_is_made_anymore() -> None:
    """存前标题读可能是过期的（2026-12-08 真机证明）。

    所以 `already-clean` / `clean-after-before-unreadable` 全部删除：任何基于存前
    那一次读的措辞都是站不住的声明。这个测试取代了旧的
    `test_clean_before_save_is_not_reported_as_dirty_clear`（钉的是已删的措辞）。
    """
    src = CALC_PS1.read_text(encoding="utf-8")
    assert "already-clean" not in src, "按 #28 删除"
    assert "clean-after-before-unreadable" not in src, "按 #28 删除"
    assert "$titleBefore" not in src and "$cleanBefore" not in src, "存前不读标题"
    block = src[src.index("if ($Save) {"):]
    assert block.index("ById 'Save'") < block.index("$title = FrameTitle"), \
        "第一次读标题必须在点 Save 之后"




def test_budget_reserves_room_for_the_save_wait(monkeypatch) -> None:
    """超时预算要覆盖存盘等待，否则一个「行为完全正确」的慢存盘会被看门狗误杀。"""
    intervals: list = []

    class _Timer:
        def __init__(self, interval, fn):
            intervals.append(interval)

        def start(self):
            return None

        def cancel(self):
            return None

    seen: dict = {}
    import subprocess
    import threading
    monkeypatch.setattr(subprocess, "Popen", _fake_popen_capture(seen))
    monkeypatch.setattr(threading, "Timer", _Timer)

    create_calc_surfaces(_ONE_SURFACE, save=True)
    create_calc_surfaces(_ONE_SURFACE, save=False)

    per_surface = BASE_TIMEOUT_S + PER_SURFACE_TIMEOUT_S
    assert intervals[0] == per_surface + BUDGET_SAVE_EXTRA_S + SAVE_WAIT_S
    assert intervals[1] == per_surface, "不存盘就不该留存盘的余量"
    assert seen["cmd"][seen["cmd"].index("-SaveWaitMs") + 1] == str(SAVE_WAIT_S * 1000)




def test_real_action_registers_calc_surfaces() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "real_action_probe_cs", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "calc_surfaces" in mod.ACTIONS
