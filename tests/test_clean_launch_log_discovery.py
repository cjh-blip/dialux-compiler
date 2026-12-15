# -*- coding: utf-8 -*-
"""clean_launch 日志发现与编码回归测试（修复打包版 70% 假超时）。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _load_clean_launch():
    spec = importlib.util.spec_from_file_location(
        "clean_launch_under_test", REPO / "scripts" / "clean_launch.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_profile_homedrive_homepath_beats_rewritten_userprofile(tmp_path, monkeypatch):
    """打包模式下 USERPROFILE/HOME 被改到 Guangshu 空目录时，仍命中 HOMEDRIVE+HOMEPATH 真实目录。"""
    fake_base = tmp_path / "Guangshu"
    real_prof = tmp_path / "RealUser"
    fake_base.mkdir()
    real_prof.mkdir()

    pid = 918273
    real_log = real_prof / f"DIALux_Logfile_{pid}.log"
    real_log.write_text("Project: Loaded\nUpdate check beendet\n", encoding="utf-8")

    drive, rest = os.path.splitdrive(str(real_prof))
    monkeypatch.delenv("GUANGSHU_REAL_USERPROFILE", raising=False)
    monkeypatch.setenv("USERPROFILE", str(fake_base))
    monkeypatch.setenv("HOME", str(fake_base))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", rest)

    cl = _load_clean_launch()
    monkeypatch.setattr(cl, "dialux_pids", lambda: [pid])

    # 复现旧逻辑盲区：Path.home() 指向 fake_base，不含日志文件
    assert not (Path.home() / f"DIALux_Logfile_{pid}.log").exists()

    # 新逻辑优先命真实目录
    dirs = cl.candidate_log_dirs()
    assert dirs[0] == real_prof
    assert cl.find_dialux_log(pid) == real_log
    assert cl.wait_project_loaded(pid, timeout_s=1.0, expect_project=True, settle_s=0) is True


def test_guangshu_real_userprofile_takes_highest_env_priority(tmp_path, monkeypatch):
    """GUANGSHU_REAL_USERPROFILE 优先于 HOMEDRIVE+HOMEPATH 与 Path.home()。"""
    fake_base = tmp_path / "Guangshu"
    hd_prof = tmp_path / "DriveHome"
    real_prof = tmp_path / "CapturedReal"
    for d in (fake_base, hd_prof, real_prof):
        d.mkdir()

    pid = 918274
    log_real = real_prof / f"DIALux_Logfile_{pid}.log"
    log_hd = hd_prof / f"DIALux_Logfile_{pid}.log"
    log_real.write_text("Update check beendet\n", encoding="utf-8")
    log_hd.write_text("stale\n", encoding="utf-8")

    drive, rest = os.path.splitdrive(str(hd_prof))
    monkeypatch.setenv("USERPROFILE", str(fake_base))
    monkeypatch.setenv("HOME", str(fake_base))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", rest)
    monkeypatch.setenv("GUANGSHU_REAL_USERPROFILE", str(real_prof))

    cl = _load_clean_launch()
    monkeypatch.setattr(cl, "dialux_pids", lambda: [pid])

    assert cl.find_dialux_log(pid) == log_real
    assert cl.wait_project_loaded(pid, timeout_s=1.0, expect_project=False, settle_s=0) is True


def test_fallback_to_path_home_when_real_profile_missing_log(tmp_path, monkeypatch):
    """HOMEDRIVE/HOMEPATH 未设或无日志时，回落到 Path.home() 仍能命中。"""
    home_dir = tmp_path / "FallbackHome"
    home_dir.mkdir()
    pid = 918275
    home_log = home_dir / f"DIALux_Logfile_{pid}.log"
    home_log.write_text("Project: Loaded\nUpdate check beendet\n", encoding="utf-8")

    monkeypatch.delenv("GUANGSHU_REAL_USERPROFILE", raising=False)
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("HOME", str(home_dir))

    cl = _load_clean_launch()
    monkeypatch.setattr(cl, "dialux_pids", lambda: [pid])

    assert home_dir in cl.candidate_log_dirs()
    assert cl.find_dialux_log(pid) == home_log
    assert cl.wait_project_loaded(pid, timeout_s=1.0, expect_project=True, settle_s=0) is True


def test_bom_and_encoding_quirks_handled_cleanly(tmp_path, monkeypatch):
    """UTF-8 BOM、UTF-16 BOM 与 GBK 混合字节都能被正确解码并识别就绪信号。"""
    prof = tmp_path / "BomUser"
    prof.mkdir()
    monkeypatch.setenv("GUANGSHU_REAL_USERPROFILE", str(prof))

    cl = _load_clean_launch()

    # 1) UTF-8 with BOM
    pid_utf8 = 918276
    p_utf8 = prof / f"DIALux_Logfile_{pid_utf8}.log"
    p_utf8.write_bytes(b"\xef\xbb\xbfProject: Loaded\r\nUpdate check beendet\r\n")
    txt_utf8 = cl.read_log_text(p_utf8)
    assert not txt_utf8.startswith("\ufeff")
    assert txt_utf8.startswith("Project: Loaded")

    monkeypatch.setattr(cl, "dialux_pids", lambda: [pid_utf8])
    assert cl.wait_project_loaded(pid_utf8, timeout_s=1.0, expect_project=True, settle_s=0) is True

    # 2) UTF-16 LE with BOM
    p_u16 = prof / "DIALux_Logfile_918277.log"
    p_u16.write_bytes("Project: Loaded\nUpdate check beendet\n".encode("utf-16"))
    txt_u16 = cl.read_log_text(p_u16)
    assert not txt_u16.startswith("\ufeff")
    assert "Update check beendet" in txt_u16

    # 3) GBK/ANSI localized bytes mixed with ASCII markers
    p_gbk = prof / "DIALux_Logfile_918278.log"
    p_gbk.write_bytes("工程路径: D:\\会议室\\a.evo\nProject: Loaded\nUpdate check beendet\n".encode("gbk"))
    txt_gbk = cl.read_log_text(p_gbk)
    assert "Project: Loaded" in txt_gbk
    assert "Update check beendet" in txt_gbk


def test_calculate_finds_bom_log_in_real_profile(tmp_path, monkeypatch):
    """calculate() 同样通过 find_dialux_log + read_log_text 读到完成时长。"""
    fake_base = tmp_path / "Guangshu"
    real_prof = tmp_path / "RealCalc"
    fake_base.mkdir()
    real_prof.mkdir()

    pid = 918279
    log_p = real_prof / f"DIALux_Logfile_{pid}.log"
    log_p.write_bytes(b"\xef\xbb\xbfCalculation: Total duration was 6.42s\n")

    drive, rest = os.path.splitdrive(str(real_prof))
    monkeypatch.delenv("GUANGSHU_REAL_USERPROFILE", raising=False)
    monkeypatch.setenv("USERPROFILE", str(fake_base))
    monkeypatch.setenv("HOME", str(fake_base))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", rest)

    cl = _load_clean_launch()
    monkeypatch.setattr(cl, "dialux_pids", lambda: [pid])

    def _fake_run(script, args, timeout=120):
        if script.name == "click_calc.ps1":
            return 0, "Started=True"
        return 0, "_illuminanceResult=516 lx"

    monkeypatch.setattr(cl, "_run", _fake_run)
    res = cl.calculate(pid, tmp_path / "work", timeout_s=2.0)
    assert res["completed"] is True
    assert res["duration_s"] == 6.42
    assert res["verdict"] == "CALCULATED"
