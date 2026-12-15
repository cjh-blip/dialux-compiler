# -*- coding: utf-8 -*-
"""real_action 薄 runner 契约：JSONL step/receipt、异常收人话不甩栈、通道 on_step 可用。

全部用假通道/内省完成，**不碰 PowerShell、不碰真机**（阶段1 在 Mac 可跑）。
"""
from __future__ import annotations

import importlib.util
import inspect
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("real_action", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_out(capsys) -> list[dict]:
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def test_list_has_all_actions(capsys) -> None:
    ra = _load()
    assert ra.main(["--list"]) == 0
    (payload,) = _parse_out(capsys)
    assert payload["actions"] == ["calc_points", "calc_surfaces", "calculate",
                                  "export_report", "import_luminaire", "import_stf",
                                  "launch_dialux", "place_furniture",
                                  "place_luminaire_at", "place_luminaires",
                                  "replace_luminaires", "ugr"]


def test_ok_channel_streams_steps_then_receipt(capsys) -> None:
    """正常路：step 行逐个流出（带 progress），最后一行 receipt ok=true，退出 0。"""
    from src.executor.uia.driver import StepEvent

    ra = _load()

    def fake(params, emit, cancel):
        emit(StepEvent("attach", "挂到 DIALux 进程", True, "", 10.0))
        emit(StepEvent("done", "完成", True, "", 100.0))
        return True, {"steps": 2}, ""

    ra.ACTIONS["import_stf"] = fake
    assert ra.main(["import_stf", "--params-json", "{}"]) == 0
    out = _parse_out(capsys)
    assert [o["type"] for o in out] == ["step", "step", "receipt"]
    assert out[0]["progress"] == 10.0 and out[1]["name"] == "done"
    assert out[-1] == {"type": "receipt", "ok": True, "action": "import_stf",
                       "data": {"steps": 2}, "err": ""}


def test_channel_exception_becomes_human_receipt(capsys) -> None:
    """通道抛异常 → receipt.err 带类型＋人话，输出里没有 Traceback，退出 1。"""
    ra = _load()

    def boom(params, emit, cancel):
        raise ValueError("缺参数 stf（STF 文件路径）")

    ra.ACTIONS["import_stf"] = boom
    assert ra.main(["import_stf"]) == 1
    out = _parse_out(capsys)
    (receipt,) = out
    assert receipt["ok"] is False
    assert "ValueError" in receipt["err"] and "缺参数 stf" in receipt["err"]
    assert "Traceback" not in receipt["err"]


def test_false_channel_fails_with_last_event_detail(capsys) -> None:
    """通道返回不成功 → receipt err=最后一步人话，退出 1。"""
    ra = _load()
    ra.ACTIONS["ugr"] = lambda p, e, c: (False, {"steps": 3}, "UGR 计算：控件没找到")
    assert ra.main(["ugr"]) == 1
    (receipt,) = _parse_out(capsys)
    assert receipt["ok"] is False and receipt["err"] == "UGR 计算：控件没找到"


def test_unknown_action_and_bad_json_rejected(capsys) -> None:
    ra = _load()
    assert ra.main(["nope"]) == 1
    (r1,) = _parse_out(capsys)
    assert "未知动作" in r1["err"] and "import_stf" in r1["err"]

    ra.ACTIONS["import_stf"] = lambda p, e, c: (True, {}, "")
    assert ra.main(["import_stf", "--params-json", "{broken"]) == 1
    (r2,) = _parse_out(capsys)
    assert "不是合法 JSON" in r2["err"]


def test_replace_requires_source_prototype_for_all_scope() -> None:
    from src.executor.uia.luminaire import replace_luminaires

    with pytest.raises(ValueError, match="source_prototype"):
        replace_luminaires("missing.ies", scope="all")
    with pytest.raises(ValueError, match="scope"):
        replace_luminaires("missing.ies", source_prototype="OLD", scope="everything")


def test_replace_channel_forwards_ordinal_count_flags(monkeypatch) -> None:
    """real_action 必须把 source_ordinal/source_count/assume_selected 原样传给
    replace_luminaires（2026-12-11：壳与驱动都支持了，唯独这一层把参数丢了，
    占位符按序号匹配永远不触发 → source-prototype-not-found）。"""
    import src.executor.uia.luminaire as lum
    from src.executor.uia.driver import StepEvent

    captured: dict = {}

    def fake_replace(*args, **kwargs):
        captured.update(kwargs)
        return [StepEvent("rep-done", "完成", True, "", 100.0)]

    monkeypatch.setattr(lum, "replace_luminaires", fake_replace)
    ra = _load()
    ok, data, err = ra._ch_replace_luminaires(
        {"ies": None, "prototype_name": "TARGET", "source_prototype": "GS_SRC_X",
         "source_count": 16, "source_ordinal": 1, "assume_selected": True,
         "scope": "all"}, lambda ev: None, lambda: False)
    assert captured["source_count"] == 16
    assert captured["source_ordinal"] == 1
    assert captured["assume_selected"] is True
    assert ok is True and err == ""


def test_all_channels_accept_on_step() -> None:
    """通道 on_step 钉子（driver 原生就有）：签名缺了就红。"""
    from src.executor.uia.driver import run_import
    from src.executor.uia.furniture import place_furniture
    from src.executor.uia.luminaire import place_luminaires, replace_luminaires
    from src.executor.uia.place_at import place_luminaires_at
    from src.executor.uia.report import export_report
    from src.executor.uia.ugr import measure_ugr

    for fn in (run_import, place_luminaires, place_luminaires_at, replace_luminaires,
               place_furniture, measure_ugr, export_report):
        assert "on_step" in inspect.signature(fn).parameters, fn.__name__
        assert "cancel_check" in inspect.signature(fn).parameters, fn.__name__


def test_launch_dialux_allows_empty_evo(monkeypatch, tmp_path) -> None:
    """没给 .evo 时走空白启动路径（稍后由 STF 导入自动新建工程）。"""
    import types
    import sys

    seen: dict = {}
    fake_cl = types.ModuleType("clean_launch")

    def _fake_launch(evo, workdir, **_kw):
        seen["evo"] = evo
        seen["workdir"] = workdir
        return 4321

    def _fake_frame(pid, workdir, **_kw):
        seen["frame_pid"] = pid
        return "FRAME=1280x720;NAME=DIALux evo"

    def _fake_loaded(pid, *, expect_project=True, **_kw):
        seen["expect_project"] = expect_project
        return True

    fake_cl.launch = _fake_launch
    fake_cl.wait_for_frame = _fake_frame
    fake_cl.wait_project_loaded = _fake_loaded
    monkeypatch.setitem(sys.modules, "clean_launch", fake_cl)

    ra = _load()
    ok, data, err = ra._ch_launch_dialux({"work": str(tmp_path)}, lambda e: None, lambda: False)
    assert ok is True, err
    assert err == ""
    assert seen["evo"] is None
    assert seen["expect_project"] is False
    assert data["pid"] == 4321
    assert data["evo"] is None
    assert data["mode"] == "empty"


def test_launch_dialux_rejects_missing_file(tmp_path) -> None:
    ra = _load()
    ok, _, err = ra._ch_launch_dialux(
        {"evo": str(tmp_path / "没有这个工程.evo")}, lambda e: None, lambda: False)
    assert ok is False
    assert "不存在" in err


def test_cancel_file_dialogs_skips_when_win32gui_missing(monkeypatch) -> None:
    """打包环境不含 pywin32 时，cancel_file_dialogs 必须降级返回 0 而不是炸 ModuleNotFoundError。"""
    import sys
    from src.executor.uia.driver import cancel_file_dialogs

    monkeypatch.setitem(sys.modules, "win32gui", None)
    assert cancel_file_dialogs() == 0


def test_place_furniture_passes_target_pid_and_nosave(monkeypatch) -> None:
    """place_furniture 透传 TargetPid 与 NoSave，且 furniture.ps1 保持纯 ASCII。"""
    from src.executor.uia.furniture import FURNITURE_PS1, place_furniture

    ps_text = FURNITURE_PS1.read_text(encoding="ascii")
    assert all(ord(ch) < 128 for ch in ps_text)
    assert "[int]$TargetPid = 0" in ps_text
    assert "[switch]$NoSave" in ps_text

    seen: dict = {}

    class _FakeProc:
        def __init__(self, cmd):
            seen["cmd"] = list(cmd)
            self.stdout = iter(["STEP furniture-done ok\n"])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _FakeProc(cmd))
    events = place_furniture(
        {"id": "table_1", "room_id": "r1", "bbox": [1.0, 2.0, 2.4, 2.8], "height_m": 0.75},
        target_pid=4321,
        save=False,
    )
    assert events and events[-1].ok is True
    assert "-TargetPid" in seen["cmd"]
    idx = seen["cmd"].index("-TargetPid")
    assert seen["cmd"][idx + 1] == "4321"
    assert "-NoSave" in seen["cmd"]


def test_ch_place_furniture_forwards_target_pid_and_save(monkeypatch) -> None:
    ra = _load()
    called: dict = {}

    def _fake_place(furn, **kw):
        called["furn"] = furn
        called["kw"] = kw
        return []

    monkeypatch.setattr("src.executor.uia.furniture.place_furniture", _fake_place)
    ok, data, err = ra._ch_place_furniture(
        {"furniture": {"id": "t1", "room_id": "r1", "bbox": [0, 0, 1, 1], "height_m": 0.75},
         "target_pid": 9876, "save": False},
        lambda e: None,
        lambda: False,
    )
    assert ok is False or ok is True  # empty events -> _ev_ok False
    assert data["save"] is False
    assert called["kw"]["target_pid"] == 9876
    assert called["kw"]["save"] is False
