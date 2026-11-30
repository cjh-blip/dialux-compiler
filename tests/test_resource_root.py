# -*- coding: utf-8 -*-
"""resource_path 的宿主覆盖（DIALUX_RESOURCE_ROOT）。

真实症状（2026-11-30，光枢冻结包）：执行器被宿主装在 ``_MEIPASS/parser/src``，
而 ``resource_path`` 默认按 ``_MEIPASS/src`` 拼，于是报
「脚本缺失：_internal\\src\\executor\\uia\\luminaire.ps1」——文件其实在
``parser/src`` 下。宿主用环境变量告诉本仓根在哪，这里钉住那条分支。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core.env import resource_path


def test_default_root_is_repo_root(monkeypatch) -> None:
    monkeypatch.delenv("DIALUX_RESOURCE_ROOT", raising=False)
    p = resource_path("src/executor/uia/luminaire.ps1")
    assert p.name == "luminaire.ps1"
    assert p.parent.name == "uia"


def test_override_root_wins(tmp_path, monkeypatch) -> None:
    root = tmp_path / "parser"
    (root / "src" / "executor" / "uia").mkdir(parents=True)
    monkeypatch.setenv("DIALUX_RESOURCE_ROOT", str(root))

    p = resource_path("src/executor/uia/luminaire.ps1")

    assert p == root / "src" / "executor" / "uia" / "luminaire.ps1"


def test_override_ignored_when_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DIALUX_RESOURCE_ROOT", str(tmp_path / "没有这个目录"))
    p = resource_path("src/executor/uia/luminaire.ps1")
    assert Path(p).parent.name == "uia", "覆盖路径不存在时要退回默认根，不能拼出野路径"
