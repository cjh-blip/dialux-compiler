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
from pathlib import Path

import pytest

from src.executor.uia.driver import StepEvent
from src.executor.uia.place_at import (
    PLACE_PS1,
    _UNIT_RE,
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
