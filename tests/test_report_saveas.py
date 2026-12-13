# -*- coding: utf-8 -*-
"""原生「另存为 -> PDF」通道契约与离线回环测试（不碰真机 DIALux）。"""
from __future__ import annotations

import importlib.util
import io
import os
import re
import subprocess
from pathlib import Path

import pytest

from src.core.env import NO_WINDOW, powershell_exe
from src.executor.uia import report as report_mod
from src.executor.uia.report import (
    ARTIFACT_STEP_NAME,
    export_report,
    export_report_saveas,
    exported_ok,
)

REPO = Path(__file__).resolve().parent.parent
SAVEAS_PS1 = REPO / "src" / "executor" / "uia" / "report_saveas.ps1"

SAVEAS_OK = (
    "STEP report-mode ok via=saveas mode=already\n"
    "STEP report-render ok act=invoke before=1 after=52\n"
    "STEP report-saveas-menu ok via=left-of-print/expand/invoke\n"
    "STEP report-pdf-options ok ok=invoke open_after_unchecked=1\n"
    "STEP report-save ok via=uia-value hop=uia-host path=fake.pdf\n"
    "STEP report-wait ok bytes=1024\n"
    "STEP report-done ok\n"
)

PRINT_OK = (
    "STEP report-mode ok via=fake\n"
    "STEP report-print ok\n"
    "STEP report-printer ok\n"
    "STEP report-save ok path=fake\n"
    "STEP report-wait ok bytes=1024\n"
    "STEP report-done ok\n"
)

BODY = [
    "DIALux report / calculation summary / room 1 / maintenance 0.80",
    "points " + " ".join(f"P{i}={i * 7}lx" for i in range(1, 41)),
]
COVER = "日期\n2026/12/13\nCreated with DIALux"


def _load_real_action():
    spec = importlib.util.spec_from_file_location("real_action", REPO / "scripts" / "real_action.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _pdf(path: Path, texts: list[str]) -> Path:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for text in texts:
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(56, 56, 540, 760), text, fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(autouse=True)
def _zero_settle(monkeypatch):
    monkeypatch.setattr(report_mod, "ARTIFACT_SETTLE_S", 0.0)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_S", 0.0)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_BUDGET_S", 0.0)


def test_saveas_ps1_pure_ascii_and_valid_ps51_syntax():
    raw = SAVEAS_PS1.read_bytes()
    bad = [(i, b) for i, b in enumerate(raw) if b >= 128]
    assert not bad, f"report_saveas.ps1 含非 ASCII 字节：首个在 {bad[0][0]}"

    if os.name == "nt":
        ps_cmd = (
            "$err = $null; $tok = $null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile("
            f"'{SAVEAS_PS1}', [ref]$tok, [ref]$err); "
            "Write-Output $err.Count; "
            "if ($err.Count -gt 0) { $err | ForEach-Object { Write-Output $_.Message }; exit 1 }"
        )
        r = subprocess.run(
            [powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=15,
            **NO_WINDOW,
        )
        assert r.returncode == 0, f"PS 5.1 AST 解析失败：{r.stdout}\n{r.stderr}"


def test_saveas_ps1_static_contracts_and_no_hardcoded_coords():
    t = SAVEAS_PS1.read_text(encoding="utf-8")
    # 主窗挑选：FindAll + 最大面积，禁 FindFirst(Children)
    assert "FindAll([System.Windows.Automation.TreeScope]::Children, $pc)" in t
    assert "$topArea -gt $mainArea" in t
    assert "FindFirst([System.Windows.Automation.TreeScope]::Children, $pc)" not in t

    # 不硬编码探针屏幕坐标
    assert "1012" not in t
    assert "201" not in t

    # 关键 UIA / Win32 控件与安全原语
    assert "FromPoint" in t and "0x62A5" in t and "ModeSelectionTabControl" in t
    for token in (
        "aid_RenderProjectDocument",
        "ButtonPrintDocument",
        "ExportFormatMenuItem_Pdf",
        "checkBoxOpenAfterExport",
        "buttonOk",
        "FileNameControlHost",
        "SendMessageTimeout",
        "0x662F",
        "WMark('gate-file-wait')",
    ):
        assert token in t, f"report_saveas.ps1 缺少契约要素 {token}"

    # 链式强转，禁直转 (UIntPtr)w
    assert "(UIntPtr)w" not in t
    assert "(UIntPtr)(long)w" in t
    assert not re.findall(r"\(UIntPtr\)(?!\(long\)|\[)", t)

    # 参数块声明全部由 export_report_saveas 发送的 -Flag
    m = re.search(r"param\((.*?)\n\)", t, re.S)
    assert m
    params = set(re.findall(r"\[(?:string|int)\]\$(\w+)", m.group(1)))
    expected_flags = {
        "PdfPath", "ProcessName", "TargetPid", "WaitTimeoutMs",
        "RenderFull", "RenderTimeoutMs", "SaveAsMenuId", "BreadCrumbPath",
    }
    assert expected_flags <= params


def test_export_report_saveas_passes_multipage_and_rejects_cover(monkeypatch, tmp_path):
    seen_cmds: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd, stdout=None, stderr=None, **kw):
            seen_cmds.append(list(cmd))
            self.stdout = io.BytesIO(SAVEAS_OK.encode("utf-8"))
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(report_mod.subprocess, "Popen", _Proc)
    fake_ps1 = tmp_path / "report_saveas.ps1"
    fake_ps1.write_text("# fake\n", encoding="utf-8")
    monkeypatch.setattr(report_mod, "REPORT_SAVEAS_PS1", fake_ps1)

    good_pdf = _pdf(tmp_path / "good.pdf", BODY)
    events = export_report_saveas(good_pdf, target_pid=12624, render_full=True)
    assert exported_ok(events)
    assert events[-1].name == ARTIFACT_STEP_NAME and events[-1].ok
    assert "-TargetPid" in seen_cmds[0] and "12624" in seen_cmds[0]
    assert "-RenderFull" in seen_cmds[0] and "1" in seen_cmds[0]

    cover_pdf = _pdf(tmp_path / "cover.pdf", [COVER])
    events_bad = export_report_saveas(cover_pdf)
    assert not exported_ok(events_bad)
    assert events_bad[-1].name == ARTIFACT_STEP_NAME and not events_bad[-1].ok


def test_export_report_auto_mode_and_fallback(monkeypatch, tmp_path):
    called_scripts: list[str] = []
    outcomes = {"saveas": SAVEAS_OK, "print": PRINT_OK}

    class _Proc:
        def __init__(self, cmd, stdout=None, stderr=None, **kw):
            file_arg = cmd[cmd.index("-File") + 1]
            called_scripts.append(Path(file_arg).name)
            txt = outcomes["saveas"] if "saveas" in file_arg else outcomes["print"]
            self.stdout = io.BytesIO(txt.encode("utf-8"))
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(report_mod.subprocess, "Popen", _Proc)
    ps_saveas = tmp_path / "report_saveas.ps1"
    ps_print = tmp_path / "report.ps1"
    ps_saveas.write_text("# fake\n", encoding="utf-8")
    ps_print.write_text("# fake\n", encoding="utf-8")
    monkeypatch.setattr(report_mod, "REPORT_SAVEAS_PS1", ps_saveas)
    monkeypatch.setattr(report_mod, "REPORT_PS1", ps_print)

    pdf = _pdf(tmp_path / "out.pdf", BODY)

    # 1. auto 下 saveas 一次成功：不调用 report.ps1
    called_scripts.clear()
    ev1 = export_report(pdf, mode="auto")
    assert exported_ok(ev1)
    assert called_scripts == ["report_saveas.ps1"]

    # 2. auto 下 saveas 失败：降级到 report.ps1 成功
    called_scripts.clear()
    outcomes["saveas"] = "STEP report-saveas-menu fail pdf-menuitem-not-found\n"
    ev2 = export_report(pdf, mode="auto")
    assert exported_ok(ev2)
    assert called_scripts == ["report_saveas.ps1", "report.ps1"]

    # 3. auto 下收到 cancel：立即停止，不降级
    called_scripts.clear()
    outcomes["saveas"] = "STEP report-mode ok via=saveas\n"
    calls = {"n": 0}

    def _cancel_after_one():
        calls["n"] += 1
        return calls["n"] >= 1

    ev3 = export_report(pdf, mode="auto", cancel_check=_cancel_after_one)
    assert any(e.name == "cancelled" for e in ev3)
    assert called_scripts == ["report_saveas.ps1"]

    # 4. 非法 mode 显式报错
    with pytest.raises(ValueError, match="mode"):
        export_report(pdf, mode="bogus")


def test_real_action_export_report_and_pid_forwarding(monkeypatch):
    import src.executor.uia.calc_point as cp_mod
    import src.executor.uia.calc_surface as cs_mod
    from src.executor.uia.driver import StepEvent

    ra = _load_real_action()
    captured: list[dict] = []

    def fake_export(pdf, **kwargs):
        captured.append({"pdf": pdf, **kwargs})
        return [StepEvent("report-done", "完成", True, "", 100.0)]

    monkeypatch.setattr(report_mod, "export_report", fake_export)
    monkeypatch.setattr(report_mod, "extract_text_layer", lambda p: "===== PAGE 1 =====\nok\n")

    ok1, d1, err1 = ra._ch_export_report({"pdf": "out.pdf", "target_pid": 88}, lambda e: None, lambda: False)
    assert ok1 and err1 == ""
    assert captured[-1]["mode"] == "auto"
    assert captured[-1]["render_full"] is True
    assert captured[-1]["target_pid"] == 88
    assert d1["mode"] == "auto"

    ok2, d2, _ = ra._ch_export_report(
        {"pdf": "out.pdf", "ids": {"printer_combo_id": "100"}},
        lambda e: None,
        lambda: False,
    )
    assert ok2 and captured[-1]["mode"] == "print" and d2["mode"] == "print"

    ok3, d3, _ = ra._ch_export_report(
        {"pdf": "out.pdf", "mode": "saveas", "render_full": False},
        lambda e: None,
        lambda: False,
    )
    assert ok3 and captured[-1]["mode"] == "saveas" and captured[-1]["render_full"] is False
    assert d3["mode"] == "saveas"

    # calc_surfaces & calc_points target_pid forwarding
    seen_cs: dict = {}
    seen_cp: dict = {}
    monkeypatch.setattr(
        cs_mod,
        "create_calc_surfaces",
        lambda surfaces, **kw: seen_cs.update(kw) or [StepEvent("c1", "c1", True, "", 100.0)],
    )
    monkeypatch.setattr(cs_mod, "calc_surfaces_succeeded", lambda evs: True)
    monkeypatch.setattr(
        cp_mod,
        "create_calc_points",
        lambda points, **kw: seen_cp.update(kw) or [StepEvent("p1", "p1", True, "", 100.0)],
    )
    monkeypatch.setattr(cp_mod, "calc_points_succeeded", lambda evs: True)
    monkeypatch.setattr(cp_mod, "calc_points_receipt", lambda evs: {"created": 1, "failed": 0})

    ok_s, _, _ = ra._ch_calc_surfaces(
        {"surfaces": [{"name": "S1", "x": 1, "y": 1, "z": 0.75, "sx": 1.0, "sy": 1.0}], "target_pid": 4321},
        lambda e: None,
        lambda: False,
    )
    ok_p, _, _ = ra._ch_calc_points(
        {"points": [{"name": "P1", "x": 1, "y": 1, "z": 0.75}], "target_pid": 4321},
        lambda e: None,
        lambda: False,
    )
    assert ok_s and seen_cs["target_pid"] == 4321
    assert ok_p and seen_cp["target_pid"] == 4321
