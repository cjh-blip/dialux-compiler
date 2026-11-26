# -*- coding: utf-8 -*-
"""只导入灯具型号（import_luminaire）的契约测试。

**不碰 DIALux、不碰 PowerShell**：这里钉的是「为什么需要这个模式」「成败怎么判」
「两个脚本的原型匹配规则是否一致」，真机行为归真机复核。

背景（2026-11-26）：按图纸坐标落灯时，落灯动作是在**工程灯具目录里挑一个已有
原型**，所以型号必须先进入目录。既有两条路都不能用：
``place`` 会连 ArrangementFromSpace 一起做（覆盖坐标与数量），
``replace`` 只对已存在的灯具换原型。缺一条「只导入」的路，
图纸灯位在产品里就只能被拒绝——这正是本轮要修的事。
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from src.executor.uia.driver import StepEvent
from src.executor.uia.luminaire import (
    LUMINAIRE_PS1,
    import_luminaire,
    import_succeeded,
)

UIA = Path(__file__).resolve().parent.parent / "src" / "executor" / "uia"
PLACE_AT_PS1 = UIA / "place_luminaire_at.ps1"


def _src(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ------------------------------------------------------------------ 成败判定


def test_import_succeeded_requires_the_done_step() -> None:
    """只到 lum-import 不算成功：那只是把文件读进去了，目录里还没有。"""
    assert not import_succeeded([StepEvent("lum-import", "导入", True, "", 50.0)])


def test_import_succeeded_accepts_requested_step() -> None:
    ev = [StepEvent("lum-import", "导入", True, "", 50.0),
          StepEvent("lum-import-requested", "已提交导入", True, "ies=x.ies verified=no", 100.0)]
    assert import_succeeded(ev)


def test_import_succeeded_rejects_partial_failure() -> None:
    ev = [StepEvent("lum-import", "导入", True, "", 50.0),
          StepEvent("lum-import-requested", "已提交导入", False, "paywall", 100.0)]
    assert not import_succeeded(ev)


def test_import_succeeded_rejects_empty() -> None:
    assert not import_succeeded([])


# ------------------------------------------------------------------ 接口形状


def test_import_luminaire_exposes_cancel_and_step_hooks() -> None:
    """与其它真机通道同构：取消链和流式进度都要能接进来。"""
    params = inspect.signature(import_luminaire).parameters
    assert "on_step" in params
    assert "cancel_check" in params
    assert "process_name" in params


def test_import_luminaire_rejects_missing_file(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        import_luminaire(tmp_path / "nope.ies")


# ------------------------------------------------------------------ 脚本契约


def test_ps1_declares_import_mode() -> None:
    """ValidateSet 少了 import，动作层传 -Mode import 会参数绑定失败。"""
    t = _src(LUMINAIRE_PS1)
    m = re.search(r"\[ValidateSet\(([^)]*)\)\]\s*\[string\]\$Mode", t)
    assert m, "luminaire.ps1 的 $Mode 没有 ValidateSet"
    assert "'import'" in m.group(1)


def test_ps1_import_mode_exits_before_arrangement() -> None:
    """import 模式必须在排布之前收尾，否则又会走自动排布、把坐标覆盖掉。"""
    t = _src(LUMINAIRE_PS1)
    assert "lum-import-requested" in t
    early = t.find("$Mode -eq 'import'")
    arrange = t.find("aid_ArrangementFromSpace")
    assert early > 0, "没有 import 模式的提前退出"
    assert arrange > early, "import 模式的退出点跑到排布之后了"


def test_place_at_ps1_accepts_candidate_list() -> None:
    """目录名和文件名不总是一致，调用方要能按优先级给多个候选。"""
    t = _src(PLACE_AT_PS1)
    assert ".Split('|')" in t


def test_place_at_ps1_strips_manufacturer_prefix_like_arrange_path() -> None:
    """同一个产品不能因为"哪个动作去放"而解析成不同型号。

    luminaire.ps1 用 ``^[^_]+_(.+)$`` 剥掉 opple_ 这类前缀，
    place_luminaire_at.ps1 必须用同一条规则。
    """
    t = _src(PLACE_AT_PS1)
    assert r"^[^_]+_(.+)$" in t


def test_place_at_ps1_reports_which_candidate_matched() -> None:
    """匹配成功要回执命中的候选，否则"放错型号"无从追。"""
    t = _src(PLACE_AT_PS1)
    assert "via=" in t


def test_import_step_name_never_claims_verified() -> None:
    """步骤名必须说"已提交导入（未验证）"，不许叫"导入完成"。

    2026-11-26 实测：给工程里没有、光通也不同的 IES，走完流程后保存，
    原型数 4→4、字节数不变、文件名在 ProjectData.dat 里 0 次命中。
    这一步的回执只能证明"流程走完"，不能证明"型号可用"。名字一旦叫 done/ok，
    上游就会把它当成结果——这正是要防的假成功。
    """
    t = _src(LUMINAIRE_PS1)
    assert "lum-import-requested" in t
    assert "verified=no" in t, "回执里必须显式标出未验证"


def test_import_action_marks_verified_false() -> None:
    """动作层返回的 data 必须带 verified=False，别让下游误会。"""
    src = (Path(__file__).resolve().parent.parent
           / "scripts" / "real_action.py").read_text(encoding="utf-8")
    seg = src[src.find("_ch_import_luminaire"):]
    seg = seg[:seg.find("def _ch_place_luminaire_at")]
    assert '"verified": False' in seg


