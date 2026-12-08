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
    BASE_TIMEOUT_S,
    BUDGET_SAVE_EXTRA_S,
    CALC_POINTS_PS1,
    DEFAULT_WORKPLANE_M,
    PER_POINT_TIMEOUT_S,
    SAVE_WAIT_S,
    _SKIP_RE,
    _UNIT_RE,
    build_point_plan,
    calc_point_skips,
    calc_points_receipt,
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


# ---------- 幂等：计划行已在工程里 ----------
def test_all_rows_skipped_is_success():
    """重跑一次、工程里已经全有：没有要放的点了，这不该报失败。"""
    events = [_ev("plan"), _ev("existing", detail="count=2 lists=1"),
              _ev("p1-skip", detail="name=A"), _ev("p2-skip", detail="name=B"),
              _ev("point-done", detail="created=0/2 skipped=2")]
    assert calc_points_succeeded(events) is True


def test_a_failed_placed_row_still_fails_even_when_others_were_skipped():
    """「都没活干」是成功；「计划里有点、它没落地」仍然是失败。"""
    events = [_ev("existing", detail="count=1 lists=1"), _ev("p1-skip", detail="name=A"),
              _ev("p2", ok=False, detail="readback-mismatch"),
              _ev("point-done", ok=False, detail="created=0/2 skipped=1 failed=1")]
    assert calc_points_succeeded(events) is False


def test_success_still_needs_the_done_step_when_rows_were_skipped():
    assert calc_points_succeeded([_ev("existing"), _ev("p1-skip")]) is False


def test_a_failed_scan_is_never_success():
    """-Dedupe 打开但看不到面板：不放点、报失败。哪怕后面碰巧有点的步骤。"""
    blocked = [_ev("plan"), _ev("existing", ok=False,
                                detail="nothing-visible count=0 lists=0 rows=0")]
    assert calc_points_succeeded(blocked) is False
    assert calc_points_succeeded(
        blocked + [_ev("p1"), _ev("point-done")]) is False


def test_skip_steps_are_not_placement_units():
    events = [_ev("p1-skip", detail="name=A"), _ev("p2")]
    assert [e.name for e in calc_point_skips(events)] == ["p1-skip"]
    assert [e.name for e in events if _UNIT_RE.match(e.name)] == ["p2"]
    assert [e.name for e in events if _SKIP_RE.match(e.name)] == ["p1-skip"]


def test_receipt_reports_already_and_deduped():
    events = [_ev("plan"), _ev("existing", detail="count=4 lists=1"),
              _ev("p1-skip", detail="name=A"), _ev("p2-skip", detail="name=B"),
              _ev("p3", detail="name=C"), _ev("point-done")]
    data = calc_points_receipt(events)
    assert data["already"] == 2
    assert data["created"] == 1
    assert data["failed"] == 0
    assert data["deduped"] is True
    assert data["existing_names"] == 4
    # real_action 的 data["skipped"] 是排除清单（[{id, reason}]），同名键会把
    # 排除理由覆盖成整数 —— 回执里不许出现这个键。
    assert "skipped" not in data


def test_receipt_without_scan_step_is_not_claimed_as_deduped():
    data = calc_points_receipt([_ev("p1"), _ev("point-done")])
    assert data["deduped"] is False
    assert data["already"] == 0
    assert data["existing_names"] == 0


def test_receipt_does_not_claim_dedupe_when_the_monitor_was_not_found():
    """读不到结果面板 = 这一轮没对过账；宁可报 False，也不要假装查过了。"""
    events = [_ev("existing", detail="count=0 lists=0"), _ev("p1"), _ev("point-done")]
    data = calc_points_receipt(events)
    assert data["deduped"] is False
    assert data["existing_names"] == 0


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


def test_ps1_dedupe_is_a_switch_and_counts_only_real_point_rows():
    """重跑叠点是加法通道的通病，但「看到 0 行」不等于「工程里没有点」。

    2026-12-08 真机：ResultGroupName 行只在本次会话算过之后才存在，重开一个存过
    结果的工程是空面板。所以去重必须是显式开关；而且只认「同时带点结果」的行——
    面行同名、同在一个面板里，按名字认会把面当成点，全跳过还报成功。
    """
    src = CALC_POINTS_PS1.read_text(encoding="utf-8")
    assert "[switch]$Dedupe" in src, "去重必须是显式开关（默认关，保持既有行为）"
    assert "[switch]$AllowEmptyPanel" in src
    assert "'ResultGroupName'" in src, "名字在结果面板的 ResultGroupName 行里"
    assert "'ResultsMonitorPointResult'" in src, "只有同时带点结果的行才算已有点"
    assert "ResultsMonitorSurface*" in src, "面行要能认出来并被排除"
    assert "nothing-visible" in src, "一条可用点行都读不到时不能放点，要报失败"
    assert "no-point-rows" in src, "有名字行但全是面行，要和「面板根本没填」分开报"
    assert "$Dedupe -and $wantName.Length -gt 0 -and $existing.ContainsKey" in src, \
        "跳过只在去重打开时生效"

    assert src.index("function ScanExistingNames") < src.index("$place = ById"), \
        "先对账，再放点"
    assert "'-skip'" in src, "已存在的行要报 p<N>-skip，不能安静跳过"

    done_block = src[src.index("Emit 'point-done'"):]
    assert "created=" in done_block and "skipped=" in done_block, \
        "point-done 要同时报建成与跳过"


def test_ps1_judges_save_by_the_title_read_after_the_save():
    """2026-12-07：对话框一竞态就报 save fail，文件其实已经写下去了。

    2026-12-08：存前的标题可能是陈旧的（两个点刚落地，标题还没带 *），所以任何
    「本来就是干净的」判词都站不住——只看 Save 之后的标题。
    """
    src = CALC_POINTS_PS1.read_text(encoding="utf-8")
    assert "GetWindowTextW" in src, "要看标题"
    assert "IndexOf('*')" in src, \
        "脏标题的判据是标题里含 *（Windows 文件名不可能含 *，星号可能在 [plan.evo*] 括号内）"
    assert "EndsWith('*')" not in src, \
        "只看尾部会把 [plan.evo*] 这种标题读成干净 → 对未保存的工程报 star-cleared"
    assert "$SaveWaitMs" in src, "等标题变干净要有上限，不能无限等"
    assert "title-unreadable" in src, "标题读不出来时不能冒充已保存"
    assert "invoke-error" not in src.replace("save-invoke-threw", ""), \
        "Invoke 抛异常不能单独判失败：文件可能已经写下去了"
    assert "(save-invoke-threw: " in src, "异常文本只作为 still-dirty 的附注保留"

    save_block = src[src.index("if ($Save)"):src.index("Emit 'point-done'")]
    assert "AnswerDialogs" in save_block, "原有的对话框应答要保留"
    assert "'star-cleared'" in save_block
    assert "'still-dirty:'" in save_block, "标题还带 * 才算没保存成功"
    assert "save-button-missing" in save_block, "Save 按钮缺失仍然算失败"
    assert "already-clean" not in src, "存前的「本来就干净」是站不住的判词"
    assert "clean-after-before-unreadable" not in src
    assert "dirtyBefore" not in src
    assert save_block.index("Invoke()") < save_block.index("$state = TitleDirty"), \
        "标题必须在 Save 之后才读"


def test_create_calc_points_reports_a_fully_skipped_run_as_success(monkeypatch):
    class _FakeProc:
        stdout = iter(["STEP plan ok count=2\n",
                       "STEP existing ok count=2 lists=1 rows=2\n",
                       "STEP p1-skip ok name=T-026-A\n",
                       "STEP p2-skip ok name=T-026-B\n",
                       "STEP save ok star-cleared\n",
                       "STEP point-done ok created=0/2 skipped=2\n"])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _FakeProc())
    points = [{"name": "T-026-A", "x": 1.0, "y": 1.0, "z": 0.75},
              {"name": "T-026-B", "x": 2.0, "y": 1.0, "z": 0.75}]
    events = create_calc_points(points, dedupe=True)

    assert calc_points_succeeded(events) is True, "全跳过 = 没有活要干，不是失败"
    data = calc_points_receipt(events)
    assert (data["already"], data["deduped"], data["created"]) == (2, True, 0)
    skip_titles = [e.title for e in events if _SKIP_RE.match(e.name)]
    assert all("跳过" in t for t in skip_titles)
    assert [e.name for e in events if e.name == "save"] == ["save"]


def test_dedupe_switches_reach_the_command_line(monkeypatch):
    seen: dict = {}

    class _FakeProc:
        def __init__(self):
            self.stdout = iter(["STEP plan ok count=1\n",
                                "STEP existing ok count=1 lists=1 rows=2\n",
                                "STEP p1-skip ok name=A\n",
                                "STEP point-done ok created=0/1 skipped=1\n"])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    import subprocess
    monkeypatch.setattr(subprocess, "Popen",
                        lambda cmd, **k: seen.setdefault("cmd", cmd) and _FakeProc())
    events = create_calc_points([{"name": "A", "x": 1.0, "y": 1.0, "z": 0.75}],
                                save=False, dedupe=True, allow_empty_panel=True)
    assert "-Dedupe" in seen["cmd"]
    assert "-AllowEmptyPanel" in seen["cmd"]
    assert "-Save" not in seen["cmd"]
    assert calc_points_succeeded(events) is True


def test_dedupe_is_off_unless_it_is_asked_for(monkeypatch):
    seen: dict = {}

    class _FakeProc:
        def __init__(self):
            self.stdout = iter(["STEP plan ok count=1\n", "STEP p1 ok\n",
                                "STEP point-done ok created=1/1 skipped=0\n"])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    import subprocess
    monkeypatch.setattr(subprocess, "Popen",
                        lambda cmd, **k: seen.setdefault("cmd", cmd) and _FakeProc())
    create_calc_points([{"name": "A", "x": 1.0, "y": 1.0, "z": 0.75}], save=False)
    assert "-Dedupe" not in seen["cmd"], "默认不读面板，行为与既有通道一致"


def test_allow_empty_panel_without_dedupe_is_refused_before_powershell(monkeypatch):
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不该启动 PowerShell")

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(ValueError, match="allow_empty_panel"):
        create_calc_points([{"name": "A", "x": 1.0, "y": 1.0, "z": 0.75}],
                           allow_empty_panel=True)
    assert called["n"] == 0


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


def test_calc_points_channel_receipt_carries_the_dedupe_numbers(monkeypatch):
    """回执要真的走通道：壳侧读到的 already/deduped 不能只活在我自己的函数里。"""
    import importlib.util

    import src.executor.uia.calc_point as cp

    spec = importlib.util.spec_from_file_location(
        "real_action_probe_receipt", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    events = [_ev("plan"), _ev("existing", detail="count=3 lists=1"),
              _ev("p1-skip", detail="name=A"), _ev("p2-skip", detail="name=B"),
              _ev("point-done", detail="created=0/2 skipped=2")]
    monkeypatch.setattr(cp, "create_calc_points", lambda *a, **k: list(events))

    ok, data, err = mod._ch_calc_points(
        {"points": [{"name": "A", "x": 1.0, "y": 1.0, "z": 0.75},
                    {"name": "B", "x": 2.0, "y": 1.0, "z": 0.75}]},
        lambda ev: None, lambda: False)

    assert ok is True and err == ""
    assert data["requested"] == 2
    assert (data["created"], data["failed"]) == (0, 0)
    assert data["already"] == 2
    assert data["deduped"] is True
    assert data["existing_names"] == 3


def _load_real_action(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        name, REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_channel_keeps_the_exclusion_list_when_the_receipt_is_merged(monkeypatch):
    """data["skipped"] 是 build_point_plan 给的排除清单（含理由），

    并入去重回执时绝不能被同名的整数覆盖掉——那会把「为什么没算这件家具」丢掉。
    """
    import src.executor.uia.calc_point as cp

    mod = _load_real_action("real_action_probe_excluded")
    events = [_ev("plan"), _ev("existing", detail="count=0 lists=1"),
              _ev("p1", detail="name=LINEARC_001_A"), _ev("point-done")]
    monkeypatch.setattr(cp, "create_calc_points", lambda *a, **k: list(events))

    ok, data, err = mod._ch_calc_points(
        {"furniture": [{"id": "LINEARC_001_A", "bbox": [0, 0, 1, 1]},
                       {"id": "LINEARC_039_E4_4CD7", "bbox": [0, 0, 0.07, 1.88]}],
         "exclude_ids": {"039": "白板（不测照度）"}},
        lambda ev: None, lambda: False)

    assert ok is True and err == ""
    assert data["skipped"] == [{"id": "LINEARC_039_E4_4CD7",
                                "reason": "白板（不测照度）"}]
    assert data["already"] == 0
    assert data["deduped"] is True


def test_save_wait_is_reserved_in_the_python_budget(monkeypatch):
    """ps1 最多等 -SaveWaitMs 才判 save；Python 的看门狗不能比它先动手。"""
    intervals: list = []

    class _FakeTimer:
        def __init__(self, interval, func):
            intervals.append(interval)
            self.daemon = False

        def start(self):
            return None

        def cancel(self):
            return None

    class _FakeProc:
        def __init__(self):
            self.stdout = iter(["STEP plan ok count=1\n", "STEP p1 ok\n",
                                "STEP point-done ok created=1/1 skipped=0\n"])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    import subprocess
    import threading
    monkeypatch.setattr(threading, "Timer", _FakeTimer)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _FakeProc())

    points = [{"name": "A", "x": 1.0, "y": 1.0, "z": 0.75}]
    create_calc_points(points, save=True)
    create_calc_points(points, save=False)

    base = BASE_TIMEOUT_S + PER_POINT_TIMEOUT_S * 1
    assert intervals == [base + SAVE_WAIT_S + BUDGET_SAVE_EXTRA_S, base]
