"""运行时路径归一化（ODA / DIALux / OCR）。

学 Mrite 的 PATH 治理思路：在启动/调用外部可执行文件前，统一到一个入口函数，
避免 DEFAULT_ODA 这种写死版本号散落在各调用点。

优先级：
1. 调用时显式 override
2. 环境变量（ODA_PATH / DIALUX_PATH / OCR_PATH）
3. 默认安装路径
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

#: Windows ``CREATE_NO_WINDOW``（0x0800_0000）：GUI 宿主（PyInstaller --noconsole）每起一次
#: 控制台子进程就会闪一个黑框。2026-12-08 用户实测：真机流程里 PowerShell / tasklist /
#: taskkill 全都会闪，「黑框一闪一闪，影响体验」。所有控制台子进程统一带 ``**NO_WINDOW``。
CREATE_NO_WINDOW = 0x0800_0000
NO_WINDOW: dict = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}


DEFAULT_ODA = r"C:\Program Files\ODA\ODAFileConverter 27.1.0\ODAFileConverter.exe"

# DIALux 启动器路径（launcher GUI 自动打开用）。安装位置本机固定，
# 参考 get_oda_path 的优先级：override > 环境变量 DIALUX_PATH > 默认路径。
DEFAULT_DIALUX = r"C:\Program Files\DIAL GmbH\DIALux\DIALux.exe"


def get_oda_path(override: Optional[str] = None) -> Path:
    """返回 ODA File Converter exe 路径，不存在则抛 RuntimeError。

    优先级：override > 环境变量 ODA_PATH > 默认安装路径。
    """
    raw = override or os.environ.get("ODA_PATH") or DEFAULT_ODA
    p = Path(raw)
    if not p.exists():
        raise RuntimeError(
            f"未找到 ODA File Converter：{p}\n"
            f"请从 https://www.opendesign.com/guestfiles/oda_file_converter 安装，"
            f"或设置环境变量 ODA_PATH，或在调用时传 override。默认安装路径：{DEFAULT_ODA}"
        )
    return p


def get_dialux_path(override: Optional[str] = None) -> Path:
    """返回 DIALux evo 可执行路径，不存在则抛 RuntimeError。

    优先级：override > 环境变量 DIALUX_PATH > 默认安装路径。
    launcher.py 自动打开 DIALux 时调用（不再各自硬编码）。
    """
    raw = override or os.environ.get("DIALUX_PATH") or DEFAULT_DIALUX
    p = Path(raw)
    if not p.exists():
        raise RuntimeError(
            f"未找到 DIALux 可执行文件：{p}\n"
            f"请设置环境变量 DIALUX_PATH，或确认安装路径。默认：{DEFAULT_DIALUX}"
        )
    return p


def get_ocr_runtime_path() -> Path:
    """返回 OCR 运行时路径，待实现。"""
    raise NotImplementedError("OCR runtime 路径未实现，待 MVP5 视觉自愈接入")


# ---------------------------------------------------------------- PyInstaller 兼容
def resource_path(rel: str | Path) -> Path:
    """把仓库内相对路径解析为运行时可用的绝对路径（兼容 PyInstaller 冻结）。

    冻结（打包成 exe）时，datas 会被解到 ``sys._MEIPASS``；未冻结时直接相对仓库根。
    调用方不要再对路径做 ``resolve()``——冻结后的 ``_MEIPASS`` 在 ``%TEMP%`` 下，
    resolve 也没意义。

    ``DIALUX_RESOURCE_ROOT`` 覆盖根目录。为什么需要它：本仓自己打 exe 时 datas
    落在 ``_MEIPASS/src``，所以默认按 ``_MEIPASS`` 拼是对的；但**宿主**（光枢）
    把执行器装在 ``_MEIPASS/parser/src``——它有自己的包布局，不该被本仓的默认
    假设绑死。实测症状：光枢冻结包里报「脚本缺失：
    _internal\\src\\executor\\uia\\luminaire.ps1」，而文件其实在 parser/src 下。

    用法::

        ps1 = resource_path("src/executor/uia/dialux_driver.ps1")
    """
    override = os.environ.get("DIALUX_RESOURCE_ROOT")
    if override and Path(override).is_dir():
        return Path(override) / rel
    frozen = getattr(sys, "_MEIPASS", None)
    base = Path(frozen) if frozen else Path(__file__).resolve().parent.parent.parent
    return base / rel


def powershell_exe() -> str:
    """PowerShell 解释器的路径：先绝对路径，实在没有才交给 PATH。

    为什么不能只写 ``"powershell"``：宿主冻结包里的 PATH 可能被改得七零八落。
    实测 2026-11-30（光枢 exe 内）：PATH 以 ``D;`` 开头，``WindowsPowerShell\\v1.0``
    根本不在里面，``subprocess`` 直接抛 ``FileNotFoundError``——看起来像"环境坏了"，
    其实是解释器没找对地方。绝对路径对宿主环境最不敏感。

    覆盖方式：``DIALUX_POWERSHELL`` 指到具体 exe（测试/特殊安装用）。
    """
    override = os.environ.get("DIALUX_POWERSHELL")
    if override and Path(override).is_file():
        return override
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    for rel in (r"System32\WindowsPowerShell\v1.0\powershell.exe",
                r"Sysnative\WindowsPowerShell\v1.0\powershell.exe"):
        candidate = Path(root) / rel
        if candidate.is_file():
            return str(candidate)
    return "powershell"
