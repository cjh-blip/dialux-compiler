# -*- coding: utf-8 -*-
"""Regression tests for v0.13.3 fixes:
- P0-1a: furniture.ps1 pure ASCII, PS 5.1 parse, checks FurnitureCatalog/CuboidWidth (not aid_DrawPoint)
- P0-1b: place_furniture_batch circuit breaker trips after max_consecutive_failures
- P1-4: calc.ps1 pure ASCII, PS 5.1 parse, calc.py passes -SaveAfter by default
- P1-6: parse_dxf accepts WALL layer rooms & LIGHT layer rectangular panel luminaires
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import ezdxf

from src.executor.uia import calc, furniture
from src.executor.uia.driver import StepEvent
from src.parser.dxf import parse_dxf

ROOT = Path(__file__).resolve().parent.parent
FURN_PS1 = ROOT / "src" / "executor" / "uia" / "furniture.ps1"
CALC_PS1 = ROOT / "src" / "executor" / "uia" / "calc.ps1"


def _ps51_parse_check(path: Path) -> None:
    if sys.platform != "win32":
        return
    cmd = (
        f"$errs = $null; [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{str(path)}', [ref]$null, [ref]$errs) | Out-Null; "
        f"if ($errs.Count -gt 0) {{ $errs | ForEach-Object {{ $_.Message }}; exit 1 }}"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, f"PS 5.1 parse error in {path.name}: {res.stdout} {res.stderr}"


def test_furniture_ps1_ascii_parse_and_tool_guard() -> None:
    raw = FURN_PS1.read_bytes()
    non_ascii = [b for b in raw if b >= 0x80]
    assert not non_ascii, f"furniture.ps1 contains {len(non_ascii)} non-ASCII bytes"
    text = raw.decode("ascii")
    assert "$toolReady = ((ById 'FurnitureCatalog'" in text
    assert "$toolReady = ((ById 'aid_DrawPoint'" not in text
    assert "TogglePattern" in text
    assert "RotationVectorControl_X" in text
    assert "RotationVectorControl_Y" in text
    _ps51_parse_check(FURN_PS1)


def test_calc_ps1_ascii_parse_and_save_after_flag() -> None:
    raw = CALC_PS1.read_bytes()
    non_ascii = [b for b in raw if b >= 0x80]
    assert not non_ascii, f"calc.ps1 contains {len(non_ascii)} non-ASCII bytes"
    text = raw.decode("ascii")
    assert "[switch]$SaveAfter" in text
    assert "calc-save" in text
    _ps51_parse_check(CALC_PS1)


def test_calc_py_passes_save_after_flag() -> None:
    captured = {}

    class _FakeProc:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = list(cmd)
            self.stdout = iter(["STEP calc-win ok pid=1\n", "STEP calc-save ok\n", "STEP calc-done ok\n"])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

    with patch.object(calc.subprocess, "Popen", side_effect=_FakeProc):
        evs = calc.calculate(target_pid=1)
    assert "-SaveAfter" in captured["cmd"]
    assert calc.calculate_succeeded(evs)


def test_place_furniture_batch_circuit_breaker() -> None:
    calls = []

    def _fake_place(item, **kwargs):
        calls.append(item["id"])
        return [StepEvent("furniture-dimensions", "写入家具尺寸", False, "cuboid-dimension-control-missing", 22.0)]

    items = [{"id": f"F{i}", "room_id": "R1", "bbox": [0, 0, 1, 1], "height_m": 0.75} for i in range(10)]
    with patch.object(furniture, "place_furniture", side_effect=_fake_place):
        events, summary = furniture.place_furniture_batch(items, max_consecutive_failures=3)

    assert len(calls) == 3
    assert summary["circuit_broken"] is True
    assert summary["failed"] == 3
    assert summary["placed"] == 0
    assert any(e.name == "furniture-circuit-break" for e in events)


def test_parse_dxf_wall_layer_and_light_panel_rects(tmp_path: Path) -> None:
    layout = tmp_path / "layout.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALL")
    doc.modelspace().add_lwpolyline(
        [(0, 0), (4800, 0), (4800, 2400), (7200, 2400), (7200, 6600), (0, 6600)],
        close=True,
        dxfattribs={"layer": "WALL"},
    )
    doc.saveas(str(layout))

    ir = parse_dxf(str(layout))
    spaces = ir["storeys"][0]["spaces"]
    assert len(spaces) == 1

    lum = tmp_path / "lum.dxf"
    doc2 = ezdxf.new("R2010")
    doc2.header["$INSUNITS"] = 4
    doc2.layers.add("LIGHT")
    for cx, cy in ((1500, 5100), (5100, 5100), (1500, 2700), (3900, 2100), (1500, 900)):
        h = 595.0 / 2.0
        doc2.modelspace().add_lwpolyline(
            [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)],
            close=True,
            dxfattribs={"layer": "LIGHT"},
        )
    doc2.saveas(str(lum))

    ir2 = parse_dxf(str(lum))
    assert ir2["_meta"]["luminaires"] == 5


def test_parse_dxf_wall_strips_and_columns_do_not_pollute_rooms_or_furniture(tmp_path: Path) -> None:
    dxf = tmp_path / "arch.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("ROOM")
    doc.layers.add("WALL")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (6000, 0), (6000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "ROOM"})
    # Shear wall strip (2.16 m2, 240mm thick), small wall strip, structural column
    msp.add_lwpolyline([(0, -300), (9000, -300), (9000, -60), (0, -60)], close=True, dxfattribs={"layer": "WALL"})
    msp.add_lwpolyline([(0, -700), (4000, -700), (4000, -500), (0, -500)], close=True, dxfattribs={"layer": "WALL"})
    msp.add_lwpolyline([(1000, 1000), (1600, 1000), (1600, 1600), (1000, 1600)], close=True, dxfattribs={"layer": "WALL"})
    doc.saveas(str(dxf))

    ir = parse_dxf(str(dxf))
    assert len(ir["storeys"][0]["spaces"]) == 1
    assert ir["storeys"][0]["spaces"][0]["furniture"] == []


def test_parse_dxf_light_rejects_non_rect_and_accepts_rotated_linear(tmp_path: Path) -> None:
    import math

    lum = tmp_path / "lum_adv.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("LIGHT")
    msp = doc.modelspace()
    # L-shape (must reject)
    msp.add_lwpolyline([(0, 0), (1000, 0), (1000, 200), (200, 200), (200, 1000), (0, 1000)], close=True, dxfattribs={"layer": "LIGHT"})
    # Degenerate zigzag (must reject)
    msp.add_lwpolyline([(2000, 0), (2300, 300), (2600, 600), (2300, 300)], close=True, dxfattribs={"layer": "LIGHT"})
    # Triangle with midpoint (must reject)
    msp.add_lwpolyline([(4000, 0), (4800, 0), (4400, 800), (4200, 400)], close=True, dxfattribs={"layer": "LIGHT"})
    # 45-deg rotated 1200x300 linear panel (must accept as linear)
    c, s = math.cos(math.pi / 4), math.sin(math.pi / 4)
    pts = [(-600, -150), (600, -150), (600, 150), (-600, 150)]
    rot_pts = [(7000 + x * c - y * s, 1000 + x * s + y * c) for x, y in pts]
    msp.add_lwpolyline(rot_pts, close=True, dxfattribs={"layer": "LIGHT"})
    # Standard 1200x200 linear luminaire (must accept as linear)
    msp.add_lwpolyline([(9000, 0), (10200, 0), (10200, 200), (9000, 200)], close=True, dxfattribs={"layer": "LIGHT"})
    doc.saveas(str(lum))

    ir = parse_dxf(str(lum))
    lums = ir["storeys"][0]["spaces"][0]["luminaires"] if ir["storeys"][0]["spaces"] else []
    assert ir["_meta"]["luminaires"] == 2
    if lums:
        assert all(item["kind"] == "linear" for item in lums)


def test_calc_py_handles_save_warn_without_failing() -> None:
    class _FakeProc:
        def __init__(self, cmd, **kwargs):
            self.stdout = iter([
                "STEP calc-win ok pid=1\n",
                "STEP calc-wait ok via=changed sec=10\n",
                "STEP calc-save warn skip=save-as-dialog-dismissed\n",
                "STEP calc-done ok\n",
            ])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

    with patch.object(calc.subprocess, "Popen", side_effect=_FakeProc):
        evs = calc.calculate(target_pid=1)
    assert calc.calculate_succeeded(evs)
    save_ev = [e for e in evs if e.name == "calc-save"][0]
    assert "warn" in save_ev.detail
    assert "save-as-dialog-dismissed" in save_ev.detail


def test_place_furniture_batch_circuit_breaker_honest_save_and_none_limit() -> None:
    def _fake_place(item, **kwargs):
        idx = int(item["id"][1:])
        if idx < 2:
            return [StepEvent("furniture-done", "完成", True, "tier=B", 100.0)]
        return [StepEvent("furniture-dimensions", "写入家具尺寸", False, "fail", 22.0)]

    items = [{"id": f"F{i}", "room_id": "R1", "bbox": [0, 0, 1, 1], "height_m": 0.75} for i in range(6)]
    with patch.object(furniture, "place_furniture", side_effect=_fake_place):
        _, summary = furniture.place_furniture_batch(items, save=True, max_consecutive_failures=3)
    assert summary["circuit_broken"] is True
    assert summary["placed"] == 2
    assert summary["saved"] is False
    assert summary["save"] is False
    assert summary["save_requested"] is True

    with patch.object(furniture, "place_furniture", side_effect=_fake_place):
        _, summary_no_limit = furniture.place_furniture_batch(items, save=False, max_consecutive_failures=None)  # type: ignore[arg-type]
    assert summary_no_limit["circuit_broken"] is False
    assert summary_no_limit["placed"] == 2
    assert summary_no_limit["failed"] == 4


def test_place_furniture_batch_cancel_stops_without_counting_failure() -> None:
    def _fake_place(item, **kwargs):
        return [StepEvent("cancelled", "已停止", False, "user cancelled", 50.0)]

    items = [{"id": f"F{i}", "room_id": "R1", "bbox": [0, 0, 1, 1], "height_m": 0.75} for i in range(4)]
    with patch.object(furniture, "place_furniture", side_effect=_fake_place):
        _, summary = furniture.place_furniture_batch(items, save=True, max_consecutive_failures=2)
    assert summary["cancelled"] is True
    assert summary["failed"] == 0
    assert summary["circuit_broken"] is False
    assert summary["saved"] is False


def test_calc_and_furniture_ps1_guards_present() -> None:
    calc_txt = CALC_PS1.read_bytes().decode("ascii")
    assert "skip=save-as-dialog-dismissed" in calc_txt
    assert "Emit 'calc-save' 'warn' 'skip=save-invoke-failed'" in calc_txt
    assert "STEP calc-save" in calc_txt
    furn_txt = FURN_PS1.read_bytes().decode("ascii")
    assert "(-not $hasToggle) -and $floorEnabled" in furn_txt
    assert "furniture-floorplan" in furn_txt
    assert "furniture-rot-warn" in furn_txt
    assert "SameNum $curRX '0' -Angle" in furn_txt
