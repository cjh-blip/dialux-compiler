# -*- coding: utf-8 -*-
"""按坐标落灯（place_luminaire_at）的契约测试。

**不碰 DIALux、不碰 PowerShell**：这里钉的是"参数校验与成败判定"，
真机行为归 ``docs/probe_place_luminaire_20261125.md`` 的实测记录与真机复核。

为什么值得单独一套：
1. 落灯是唯一能把"图纸灯位"变成"DIALux 里的灯"的通道，参数错了会静默跑到
   别的位置——比崩掉更危险（下游数量校验只看数量，看不出来位置错了）。
2. ``place_at_succeeded`` 必须拒绝"部分成功"：少落一盏就意味实算的不是本方案。
"""
from __future__ import annotations

import inspect
import json
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

from src.executor.uia import place_at as place_at_mod
from src.executor.uia.driver import StepEvent
from src.executor.uia.place_at import (
    PLACE_PS1,
    _UNIT_RE,
    _read_mark,
    normalize,
    place_at_succeeded,
    place_luminaires_at,
)

REPO = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ 参数规整

def test_normalize_groups_same_prototype_together() -> None:
    """同型号必须相邻，否则每盏都要重开目录选类型，慢且易错。"""
    rows = normalize([
        {"x": 1, "y": 1, "z": 4, "prototype": "B"},
        {"x": 2, "y": 2, "z": 4, "prototype": "A"},
        {"x": 3, "y": 3, "z": 4, "prototype": "B"},
    ])
    assert [r["prototype"] for r in rows] == ["A", "B", "B"]
    # 组内保持原顺序
    assert [r["x"] for r in rows if r["prototype"] == "B"] == [1.0, 3.0]


def test_normalize_defaults_rot_z_to_zero() -> None:
    (row,) = normalize([{"x": 0, "y": 0, "z": 4}])
    assert row["rot_z"] == 0.0
    assert row["prototype"] == ""


def test_normalize_rejects_empty_list() -> None:
    """空清单必须拒绝：没有对象就没有可验证的东西，不能"成功"返回。"""
    with pytest.raises(ValueError, match="为空"):
        normalize([])


def test_normalize_rejects_missing_coordinate() -> None:
    with pytest.raises(ValueError, match="缺字段"):
        normalize([{"y": 1, "z": 4}])


def test_normalize_rejects_non_numeric_coordinate() -> None:
    with pytest.raises(ValueError, match="不是数值"):
        normalize([{"x": "左边一点", "y": 1, "z": 4}])


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_normalize_rejects_non_finite(bad: float) -> None:
    """NaN/inf 不能静默通过：它会让位置比较永远不相等，错误被掩盖。"""
    with pytest.raises(ValueError, match="不是有限数"):
        normalize([{"x": bad, "y": 0, "z": 4}])


def test_normalize_rejects_non_dict_row() -> None:
    with pytest.raises(ValueError, match="不是对象"):
        normalize([[1, 2, 3]])


def test_normalize_keeps_exact_values() -> None:
    """不做四舍五入：逐位保真是这条通道存在的理由。"""
    rows = normalize([{"x": 3.3359999999999999, "y": -3.0659999999999998,
                       "z": 0.0, "rot_z": 90.0}])
    assert rows[0]["x"] == 3.3359999999999999
    assert rows[0]["y"] == -3.0659999999999998
    assert rows[0]["rot_z"] == 90.0


# ------------------------------------------------------------------ 成败判定

def _ev(name: str, ok: bool = True) -> StepEvent:
    return StepEvent(name=name, title=name, ok=ok, detail="", progress=0.0)


def test_succeeded_when_all_placed_and_done() -> None:
    events = [_ev("plan"), _ev("nav"), _ev("p1"), _ev("p2"),
              _ev("save"), _ev("place-done")]
    assert place_at_succeeded(events) is True


def test_partial_success_is_a_failure() -> None:
    """一盏失败整批判死：否则下游以为落的是完整方案。"""
    events = [_ev("p1"), _ev("p2", ok=False), _ev("place-done")]
    assert place_at_succeeded(events) is False


def test_missing_done_step_is_a_failure() -> None:
    """没跑到收尾步说明中途断了，不能当成功。"""
    events = [_ev("p1"), _ev("p2")]
    assert place_at_succeeded(events) is False


def test_empty_events_is_a_failure() -> None:
    assert place_at_succeeded([]) is False


def test_events_without_placement_steps_is_a_failure() -> None:
    """只有 plan/nav/save 但一盏都没落——保存了个寂寞，不能算成功。"""
    events = [_ev("plan"), _ev("nav"), _ev("save"), _ev("place-done")]
    assert place_at_succeeded(events) is False


# ------------------------------------------------------------------ 静态契约

def test_ps1_exists_and_is_pure_ascii() -> None:
    """PS 5.1 按 GBK 读无 BOM 的 .ps1，中文注释会炸括号。"""
    assert PLACE_PS1.is_file(), f"驱动脚本缺失：{PLACE_PS1}"
    bad = [(i, b) for i, b in enumerate(PLACE_PS1.read_bytes()) if b >= 128]
    assert not bad, f"含 {len(bad)} 个非 ASCII 字节，首个在偏移 {bad[0][0]}"


def test_ps1_declares_the_params_python_passes() -> None:
    """参数名两边必须对得上；对不上时 PowerShell 会静默用默认值。"""
    src = PLACE_PS1.read_text(encoding="utf-8")
    for name in ("$PlanPath", "$ProcessName", "$Save"):
        assert name in src, f"驱动脚本缺参数 {name}"


def test_public_api_accepts_on_step_and_cancel() -> None:
    params = inspect.signature(place_luminaires_at).parameters
    assert "on_step" in params
    assert "cancel_check" in params


def test_action_registered_in_real_action() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "real_action_probe", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "place_luminaire_at" in mod.ACTIONS


# ------------------------------------------------------------------ 与 PowerShell 的交接

def test_writes_plan_json_and_cleans_up(monkeypatch, tmp_path) -> None:
    """落灯清单要真的写进临时 JSON，并且用完删掉（不含开发机路径残留）。"""
    seen: dict = {}

    class _FakeProc:
        stdout = iter([
            "STEP plan ok count=2\n",
            "STEP nav ok\n",
            "STEP p1 ok want=1,2,4\n",
            "STEP p2 ok want=3,4,4\n",
            "STEP save ok\n",
            "STEP place-done ok count=2\n",
        ])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        # 抓 -PlanPath 指向的文件内容
        idx = cmd.index("-PlanPath") + 1
        plan_path = Path(cmd[idx])
        seen["cmd"] = cmd
        seen["exists_during"] = plan_path.is_file()
        seen["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        seen["path"] = plan_path
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    events = place_luminaires_at([
        {"x": 3, "y": 4, "z": 4, "prototype": "B"},
        {"x": 1, "y": 2, "z": 4, "prototype": "A"},
    ])

    assert seen["exists_during"] is True
    # 已按型号分组：A 在前
    assert [p["prototype"] for p in seen["plan"]["placements"]] == ["A", "B"]
    assert seen["plan"]["placements"][0]["x"] == 1.0
    assert "-Save" in seen["cmd"]
    # 临时文件用完删除
    assert not seen["path"].exists()
    assert place_at_succeeded(events) is True


def test_save_false_omits_the_switch(monkeypatch) -> None:
    seen: dict = {}

    class _FakeProc:
        stdout = iter(["STEP p1 ok\n", "STEP place-done ok\n"])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        seen["cmd"] = cmd
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    place_luminaires_at([{"x": 0, "y": 0, "z": 4}], save=False)
    assert "-Save" not in seen["cmd"]


def test_invalid_placements_never_start_powershell(monkeypatch) -> None:
    """参数非法时连进程都不该起——避免 DIALux 被半路改动。"""
    called = {"n": 0}

    def fake_popen(cmd, **kwargs):
        called["n"] += 1
        raise AssertionError("不该启动 PowerShell")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(ValueError):
        place_luminaires_at([{"x": float("nan"), "y": 0, "z": 4}])
    assert called["n"] == 0


# ------------------------------------------------- 真机抓出的两个 bug 的回归钉子

def test_plan_and_place_done_are_not_counted_as_units() -> None:
    """`plan` / `place-done` 不能当成"第 N 盏"。

    2026-11-25 真机日志里出现「落第 lan 盏」「落第 lace-done 盏」——
    原因是判据写成 startswith("p")，把这两个步名也吃了进去。
    这里同时钉住标题文案。
    """
    events = [_ev("plan"), _ev("nav"), _ev("p1"), _ev("save"), _ev("place-done")]

    units = [e for e in events if _UNIT_RE.match(e.name)]
    assert [e.name for e in units] == ["p1"]
    # 只有 p<n> 会拿到"落第 n 盏"
    for e in events:
        if _UNIT_RE.match(e.name):
            continue
        assert "落第" not in e.title


def test_place_at_succeeded_ignores_plan_and_done(monkeypatch) -> None:
    """就算没有 plan/nav，只有 p1..pN + place-done 也必须能判成功。"""

    class _FakeProc:
        stdout = iter(["STEP p1 ok\n", "STEP p2 ok\n", "STEP place-done ok\n"])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _FakeProc())
    events = place_luminaires_at([{"x": 0, "y": 0, "z": 4},
                                  {"x": 1, "y": 0, "z": 4}])
    units = [e for e in events if _UNIT_RE.match(e.name)]
    assert len(units) == 2
    assert place_at_succeeded(events) is True


def test_ps1_does_not_reuse_the_save_switch_name() -> None:
    """`$save` 与 `[switch]$Save` 在 PowerShell 里是同一个名字（大小写不敏感）。

    真机上表现为：把 AutomationElement 赋给 SwitchParameter → 保存那步抛
    「不能将 AutomationElement 转换为 SwitchParameter」，落灯全绿但**没有存盘**，
    解包后 delta=0。这个坑只能在真机撞，所以用静态断言钉住。
    """
    src = PLACE_PS1.read_text(encoding="utf-8")
    # 逐行找形如 `$save =` 的赋值（排除 $saveBtn 之类的合法名）
    offenders = [ln.strip() for ln in src.splitlines()
                 if re.match(r"^\$save\s*=", ln.strip(), re.IGNORECASE)]
    assert not offenders, f"与 [switch]$Save 重名：{offenders}"


# ------------------------------------------------------------------ 超时：必须真能终止

class _StuckStdout:
    """前几行正常吐，之后一直卡着——模拟 PowerShell 在某个 UIA 调用上不返回。"""

    def __init__(self, lines, stop: threading.Event, block: bool = True) -> None:
        self._lines = list(lines)
        self._stop = stop
        self._block = block

    def __iter__(self):
        return self

    def __next__(self):
        if self._lines:
            return self._lines.pop(0)
        if self._block:
            self._stop.wait(5)
        raise StopIteration


class _Proc:
    """最小假进程：够 place_at 用，不碰真管道。"""

    pid = 4242

    def __init__(self, lines, stop, alive=True, stderr=None, block=True) -> None:
        self.stdout = _StuckStdout(lines, stop, block=block)
        self.stderr = stderr
        self._alive = alive

    def poll(self):
        return None if self._alive else 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self._alive = False


def _budget(monkeypatch, per_unit: float) -> None:
    monkeypatch.setattr(place_at_mod, "BASE_TIMEOUT_S", 0)
    monkeypatch.setattr(place_at_mod, "PER_UNIT_TIMEOUT_S", per_unit)


def test_budget_kills_the_orphan_shell_when_the_shim_already_exited(monkeypatch) -> None:
    """shim 已退、真解释器还握着管道时，必须按 ParentProcessId 反查并杀掉。

    2026-12-07 的遗留洞：只按 ``proc.pid`` 树杀，shim 一退就什么都杀不到，
    读循环等不到 EOF，426 s 的预算形同虚设，最后仍是外层 600 s 看门狗收尸。
    """
    stop = threading.Event()
    killed: list = []
    queried: list = []

    def fake_taskkill(pid):
        killed.append(pid)
        stop.set()              # 杀掉任何一个就等于管道会关，读循环立刻收尾
        return True

    def fake_children(pid):
        queried.append(pid)
        return [(777, r'"C:\pwsh.exe" -NoProfile -File "D:\...\place_luminaire_at.ps1"')]

    monkeypatch.setattr(place_at_mod, "_taskkill", fake_taskkill)
    monkeypatch.setattr(place_at_mod, "_children_with_cmdline", fake_children)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc([], stop, alive=False))
    _budget(monkeypatch, 0.05)

    events = place_luminaires_at([{"x": 0, "y": 0, "z": 4}])

    assert queried == [4242], "shim 退了就必须反查子进程，不能只试一次树杀"
    assert 777 in killed
    assert any(e.name == "timeout" for e in events)


def test_budget_never_kills_a_foreign_child(monkeypatch) -> None:
    """反查出来的子进程若不是解释器，不许动——误杀的代价比超时大。"""
    stop = threading.Event()
    killed: list = []

    monkeypatch.setattr(place_at_mod, "_taskkill",
                        lambda pid: (killed.append(pid), stop.set(), True)[2])
    monkeypatch.setattr(place_at_mod, "_children_with_cmdline",
                        lambda pid: [(888, r"C:\Windows\notepad.exe 笔记.txt")])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc([], stop, alive=False))
    _budget(monkeypatch, 0.05)

    place_luminaires_at([{"x": 0, "y": 0, "z": 4}])

    assert 888 not in killed


def test_timeout_reports_how_many_landed_instead_of_hanging(monkeypatch) -> None:
    """超时也要交回执：落了 N/M 盏，而不是让外层等 600 s 什么都不知道。"""
    stop = threading.Event()

    monkeypatch.setattr(place_at_mod, "_taskkill", lambda pid: (stop.set(), True)[1])
    monkeypatch.setattr(place_at_mod, "_children_with_cmdline", lambda pid: [])
    monkeypatch.setattr(subprocess, "Popen",
                        lambda *a, **k: _Proc(["STEP p1 ok\n", "STEP p2 ok\n"], stop))
    _budget(monkeypatch, 0.05)

    started = time.monotonic()
    events = place_luminaires_at([{"x": 0, "y": 0, "z": 4},
                                  {"x": 1, "y": 0, "z": 4},
                                  {"x": 2, "y": 0, "z": 4}])
    elapsed = time.monotonic() - started

    assert elapsed < 3, "预算到点后必须立刻返回，不能等满外层看门狗"
    timeout_ev = [e for e in events if e.name == "timeout"]
    assert timeout_ev, "超时必须有回执"
    assert "2/3" in timeout_ev[0].detail
    assert place_at_succeeded(events) is False


def test_stderr_is_not_read_while_the_process_is_still_alive(monkeypatch) -> None:
    """进程活着时读 stderr 会变成第二个阻塞点，把刚修好的 stdout 白修一遍。"""

    class _Boom:
        def read(self):
            raise AssertionError("进程未退出就读 stderr：这里会永久阻塞")

    stop = threading.Event()
    monkeypatch.setattr(place_at_mod, "_taskkill", lambda pid: True)
    monkeypatch.setattr(place_at_mod, "_children_with_cmdline", lambda pid: [])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(
        ["STEP p1 ok\n", "STEP place-done ok\n"], stop, alive=True,
        stderr=_Boom(), block=False))

    events = place_luminaires_at([{"x": 0, "y": 0, "z": 4}])
    assert place_at_succeeded(events) is True


# ------------------------------------------------------------------ 打点：卡住时指认现场

def test_read_mark_turns_the_last_line_into_a_sentence(tmp_path) -> None:
    """驱动写的是一行 `label 毫秒`；这里要变成「哪一步、多久没动」。"""
    p = tmp_path / "m.mark"
    p.write_text("p22.pos-write 300000", encoding="ascii")

    text = _read_mark(p, 426)

    assert "p22.pos-write" in text
    assert "126s" in text


def test_read_mark_returns_nothing_when_there_is_nothing_to_say(tmp_path) -> None:
    empty = tmp_path / "empty.mark"
    empty.write_text("", encoding="ascii")
    garbage = tmp_path / "bad.mark"
    garbage.write_text("no-number-here", encoding="ascii")

    assert _read_mark(empty, 426) == ""
    assert _read_mark(garbage, 426) == ""
    assert _read_mark(tmp_path / "missing.mark", 426) == ""


def test_state_path_is_passed_and_the_file_is_cleaned_up(monkeypatch) -> None:
    """打点文件必须真的交给驱动，跑完必须删掉——不留垃圾。"""
    seen: dict = {}

    class _P:
        stdout = iter(["STEP p1 ok\n", "STEP place-done ok\n"])
        stderr = None

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        path = Path(cmd[cmd.index("-StatePath") + 1])
        seen["path"] = path
        seen["existed"] = path.is_file()
        return _P()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    place_luminaires_at([{"x": 0, "y": 0, "z": 4}])

    assert seen["existed"] is True
    assert not seen["path"].exists(), "跑完还留着 .mark 就是垃圾"


def test_timeout_detail_names_the_step_that_hung(monkeypatch) -> None:
    """超时回执要说出「停在哪一步」，否则 600 s 等完还是不知道。"""
    stop = threading.Event()

    def fake_popen(cmd, **kwargs):
        path = Path(cmd[cmd.index("-StatePath") + 1])
        path.write_text("p22.pos-write 0", encoding="ascii")
        return _Proc([], stop, alive=False)

    monkeypatch.setattr(place_at_mod, "_taskkill", lambda pid: (stop.set(), True)[1])
    monkeypatch.setattr(place_at_mod, "_children_with_cmdline", lambda pid: [])
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    _budget(monkeypatch, 0.05)

    events = place_luminaires_at([{"x": 0, "y": 0, "z": 4}])

    detail = [e for e in events if e.name == "timeout"][0].detail
    assert "p22.pos-write" in detail


def test_ps1_marks_each_risky_step_before_it_calls_into_uia() -> None:
    """打点必须写在调用**之前**，否则卡住时文件里还是上一步。

    这一条只能静态钉：真机上"卡在某一调用"不是每次都能复现。
    """
    src = PLACE_PS1.read_text(encoding="utf-8")

    pairs = [
        ("$tag + '.drawpoint'", "$dp = ById 'aid_DrawPoint'"),
        ("$tag + '.click'", "[PL.U]::SetCursorPos"),
        ("$tag + '.dialogs'", "[void](AnswerDialogs)"),
        ("$tag + '.pos-read'", "ById 'PositionVectorControl_X'"),
        ("$tag + '.pos-write'", "SetValText $xEl"),
        ("save.button", "$saveBtn.GetCurrentPattern"),
    ]
    for mark, call in pairs:
        assert mark in src, f"缺打点：{mark}"
        assert src.index(mark) < src.index(call), f"{mark} 必须在 {call} 之前"

    assert "StatePath" in src, "驱动必须接收打点文件路径"


# ------------------------------------------------- 落前去重：幂等重跑（2026-12-07）

#: 为什么要这几条：落灯是**加法**，脚本里零处 delete。重跑一次就多一套灯
#: （run-7cc4c7f161 的 56 盏 = 28 原有 + 28 又落一遍），而下游数量校验只看
#: 总数，分不清「图纸 28 盏」和「两遍各 28 盏」。去重必须发生在**落之前**。

def test_partition_matches_same_position_and_keeps_the_rest() -> None:
    rows = [
        {"x": 1.0, "y": 2.0, "z": 4.0, "prototype": ""},
        {"x": 5.0, "y": 6.0, "z": 4.0, "prototype": ""},
    ]
    todo, skipped = place_at_mod.partition_existing(rows, [(1.0, 2.0, 4.0)])
    assert [r["x"] for r in todo] == [5.0]
    assert [r["x"] for r in skipped] == [1.0]


def test_partition_tolerance_is_centimetres_not_metres() -> None:
    """5 cm 内算同一盏；差 10 cm 是另一盏——放宽会把相邻的灯静默吞掉。"""
    rows = [
        {"x": 1.00, "y": 2.00, "z": 4.0},
        {"x": 1.10, "y": 2.00, "z": 4.0},
    ]
    todo, skipped = place_at_mod.partition_existing(rows, [(1.02, 2.0, 4.0)])
    assert len(skipped) == 1 and len(todo) == 1
    assert todo[0]["x"] == 1.10


def test_z_rounding_does_not_break_dedupe() -> None:
    """真机实测：.evo 里 z=4.0，图纸写 3.98。差 2 cm 是舍入，必须仍判同一盏。

    2026-12-07 撞到的坑：容差卡 2 cm 时 4.0-3.98=0.020000000000000018 > 0.02，
    去重整批失效，等于又退回「重跑多一套灯」。
    """
    rows = [{"x": 0.9455, "y": 7.091, "z": 3.98}]
    todo, skipped = place_at_mod.partition_existing(rows, [(0.945, 7.091, 4.0)])
    assert len(skipped) == 1 and not todo


def test_partition_respects_multiplicity() -> None:
    """清单里同一位置两盏（叠装），工程里只有一盏时仍要补第二盏。"""
    rows = [{"x": 1.0, "y": 2.0, "z": 4.0}] * 2
    todo, skipped = place_at_mod.partition_existing(rows, [(1.0, 2.0, 4.0)])
    assert len(skipped) == 1 and len(todo) == 1


def test_skip_all_never_starts_powershell(monkeypatch) -> None:
    """全部已在工程里：一盏都不用落，也不该去动 DIALux（不会有半成品）。"""
    monkeypatch.setattr(place_at_mod, "existing_positions",
                        lambda evo: [(1.0, 2.0, 4.0), (3.0, 4.0, 4.0)])

    def boom(*a, **k):
        raise AssertionError("全都在，不该启动 PowerShell")

    monkeypatch.setattr(subprocess, "Popen", boom)
    events = place_luminaires_at(
        [{"x": 1.0, "y": 2.0, "z": 4.0}, {"x": 3.0, "y": 4.0, "z": 4.0}],
        evo="x.evo", skip_existing=True)

    assert place_at_succeeded(events) is True
    assert [e.name for e in events if e.name[:1] == "x"] == ["x1", "x2"]
    assert [e.name for e in events if _UNIT_RE.match(e.name)] == []
    done = [e for e in events if e.name == "place-done"][0]
    assert "placed=0/2" in done.detail and "skipped=2" in done.detail


def test_partial_overlap_places_only_the_delta(monkeypatch) -> None:
    """工程里已有 2 盏、清单 3 盏：只把缺的那 1 盏写进 plan。"""
    monkeypatch.setattr(place_at_mod, "existing_positions",
                        lambda evo: [(1.0, 2.0, 4.0), (3.0, 4.0, 4.0)])
    seen: dict = {}

    class _FakeProc:
        stdout = iter(["STEP p1 ok\n", "STEP place-done ok\n"])
        stderr = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        plan_path = Path(cmd[cmd.index("-PlanPath") + 1])
        seen["plan"] = json.loads(plan_path.read_text(encoding="utf-8"))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    events = place_luminaires_at(
        [{"x": 1.0, "y": 2.0, "z": 4.0},
         {"x": 3.0, "y": 4.0, "z": 4.0},
         {"x": 9.0, "y": 9.0, "z": 4.0}],
        evo="x.evo", skip_existing=True)

    assert [p["x"] for p in seen["plan"]["placements"]] == [9.0]
    assert place_at_succeeded(events) is True
    # 跳过的盏仍留在事件流里，壳侧靠它记账
    assert len([e for e in events if e.name[:1] == "x"]) == 2


def test_skip_existing_without_evo_is_refused(monkeypatch) -> None:
    """要去重却不给工程：拒绝，不退回盲落。"""
    called = {"n": 0}

    def fake_popen(*a, **k):
        called["n"] += 1
        raise AssertionError("不该启动")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(ValueError, match="需要 evo"):
        place_luminaires_at([{"x": 0, "y": 0, "z": 4}], skip_existing=True)
    assert called["n"] == 0


def test_unreadable_evo_is_refused_not_ignored(monkeypatch) -> None:
    """读不出工程时不能「当作没有灯」照落——那正是重复落灯的成因。"""
    def boom(evo):
        raise FileNotFoundError(evo)

    monkeypatch.setattr(place_at_mod, "existing_positions", boom)
    with pytest.raises(RuntimeError, match="读不出工程里已有的灯"):
        place_luminaires_at([{"x": 0, "y": 0, "z": 4}],
                            evo="missing.evo", skip_existing=True)


def test_real_action_passes_evo_through() -> None:
    """壳给的 evo 必须一路传到 dc：断了就退回盲落，前面所有守卫都白设。"""
    src = (REPO / "scripts" / "real_action.py").read_text(encoding="utf-8")
    assert 'params.get("evo")' in src
    assert "skip_existing=bool(evo)" in src
    assert '"already": already' in src


def test_place_ps1_refuses_missing_prototype() -> None:
    r"""2026-12-09 真机：落灯清单不带 prototype 时，(first) 兜底静默落了
    DIALux 占位灯（「请替换」20 lm，48 m2 只有 1.87 lx，回执却 placed=12）。
    空的 prototype 是调用方契约违约，必须人话失败并带目录条目清单，不许猜。"""
    src = PLACE_PS1.read_text(encoding="utf-8")
    assert "prototype-missing" in src, "缺型号的失败码不在"
    assert "$matchedBy = '(first)'" not in src, "(first) 静默兜底必须已移除"
    assert "have=" in src, "失败要带目录条目清单"
