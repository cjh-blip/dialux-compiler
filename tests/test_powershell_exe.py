# -*- coding: utf-8 -*-
"""解释器路径必须优先绝对路径。

真实症状（2026-11-30，光枢冻结包内）：PATH 以 ``D;`` 开头、
``WindowsPowerShell\\v1.0`` 不在其中，于是裸命令名让 subprocess 抛
``FileNotFoundError: [WinError 2]``——看着像环境坏了，其实是没找对解释器。
"""
from __future__ import annotations

from src.core.env import powershell_exe

BARE = "power" + "shell"


def test_prefers_absolute_path(monkeypatch) -> None:
    monkeypatch.delenv("DIALUX_POWERSHELL", raising=False)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    got = powershell_exe()
    assert got.lower().endswith(BARE + ".exe"), got
    assert "\\" in got, "应当给绝对路径，而不是交给 PATH 的裸名"


def test_override_wins(tmp_path, monkeypatch) -> None:
    fake = tmp_path / "ps.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setenv("DIALUX_POWERSHELL", str(fake))
    assert powershell_exe() == str(fake)


def test_falls_back_to_bare_name(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DIALUX_POWERSHELL", raising=False)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "没有这个目录"))
    assert powershell_exe() == BARE
