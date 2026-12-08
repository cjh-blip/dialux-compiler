"""控制台子进程必须带 ``CREATE_NO_WINDOW``（回归闸）。

背景（2026-12-08，用户实测）：GUI 宿主是 PyInstaller ``--noconsole``，它每起一次
PowerShell / tasklist / taskkill，Windows 就给子进程分配一个新的控制台窗口 —— 用户看到
的就是「一个黑色的像终端的东西，闪一闪又没」。其中 ``/api/real/status`` 每 8 秒轮询一次
``tasklist``，所以「只要窗口开着就一直在闪」。

修法：``src/core/env.py`` 的 ``NO_WINDOW``（Windows 下 ``{"creationflags": 0x0800_0000}``），
所有控制台子进程统一 ``**NO_WINDOW``。这个测试守住它：新增调用忘了带，直接红。

不在此列的只有真窗口程序（DIALux 本体）：隐藏它等于把交互界面藏了。
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

#: 允许不带隐藏标志的文件（相对 src/）
ALLOW = {
    "ui/launcher.py",      # 启动 DIALux.exe 本体：GUI，必须可见
}

ACCEPT_NAMES = {"NO_WINDOW", "no_window_kwargs"}


def _is_hidden(node: ast.Call) -> bool:
    for k in node.keywords:
        if k.arg == "creationflags":
            return True
        if k.arg is not None:
            continue
        v = k.value
        if isinstance(v, ast.Call):
            name = getattr(v.func, "id", None) or getattr(v.func, "attr", None)
        elif isinstance(v, ast.Name):
            name = v.id
        elif isinstance(v, ast.Attribute):
            name = v.attr
        else:
            name = None
        if name in ACCEPT_NAMES:
            return True
    return False


def test_subprocess_calls_hide_console():
    missing: list[str] = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC).as_posix()
        if rel in ALLOW:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                    and fn.value.id == "subprocess"):
                continue
            if not _is_hidden(node):
                missing.append(f"src/{rel}:{node.lineno} subprocess.{fn.attr}")

    assert not missing, (
        "以下子进程没带 **NO_WINDOW，GUI 版会闪黑框：\n  " + "\n  ".join(missing)
    )


def test_no_window_constant_shape():
    """非 Windows 下必须是空 dict，否则 subprocess 会拒收 creationflags。"""
    import os
    import sys

    sys.path.insert(0, str(SRC.parent))
    try:
        from src.core.env import CREATE_NO_WINDOW, NO_WINDOW
    finally:
        sys.path.pop(0)

    assert CREATE_NO_WINDOW == 0x08000000
    if os.name == "nt":
        assert NO_WINDOW == {"creationflags": CREATE_NO_WINDOW}
    else:
        assert NO_WINDOW == {}
