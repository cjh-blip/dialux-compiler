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

    2026-11-26 两次实测：
    1) 只走完文件对话框就报 ok 时，保存后工程原型数 4→4、字节数不变、
       文件名在 ProjectData.dat 里 0 次命中 —— 假成功。
    2) 补上「点完成」后，产品真的可用（落下的灯对象名为
       ``NVC PROBE_IMPORT_002.IES``），但工程文件里依然数不到新原型，
       因为导入的是**目录项**，不是序列化的 prototype。
    所以"流程走完"永远不等于"型号可用"，名字不能声称 done，
    判据只能交给下游：落灯时能不能选中这个原型。
    """
    t = _src(LUMINAIRE_PS1)
    assert "lum-import-requested" in t
    assert "verified=no" in t, "回执里必须显式标出未验证"


def test_ps1_copies_new_ies_into_the_dialog_folder() -> None:
    """全新 IES 不在对话框当前目录时，必须复制进去再按名选中。

    2026-11-30 真机：PROBE_NEW_009 放在独立目录，对话框显示另一个目录。
    旧代码只写文件名框，Open 不生效，回退按名找不到 → target-not-in-dialog。
    新路线必须：
    1) 从地址栏读出对话框当前目录（多个 ToolbarWindow32，只有地址栏带路径）；
    2) 把 IES 复制进去；
    3) 取消并重开对话框；
    4) 按文件名选中。
    这里只看代码里有没有这条链，真机行为归 probe 复核。
    """
    t = _src(LUMINAIRE_PS1)
    assert "function Get-DialogFolder" in t, "没有读对话框目录的入口"
    assert "ToolbarWindow32" in t, "地址栏是 ToolbarWindow32，不能只靠 UIA 面包屑"
    assert "function Copy-IesIntoFolder" in t, "没有把 IES 复制进目录的动作"
    assert "function Select-DialogRow" in t, "没有按文件名选中行的动作"
    assert "lum-folder" in t and "lum-copy" in t, "复制路线要有独立回执"
    assert "'route=' + $route" in t, "回执要带路线名"
    assert "$route = 'folder'" in t, "回执要能标出复制路线"


def test_import_action_marks_verified_false() -> None:
    """动作层返回的 data 必须带 verified=False，别让下游误会。"""
    src = (Path(__file__).resolve().parent.parent
           / "scripts" / "real_action.py").read_text(encoding="utf-8")
    seg = src[src.find("_ch_import_luminaire"):]
    seg = seg[:seg.find("def _ch_place_luminaire_at")]
    assert '"verified": False' in seg




# ---------------------------------------------------------------- 导入向导


def test_ps1_finishes_the_import_wizard() -> None:
    """Open 之后必须点「完成」，否则 evo 根本不会把产品放进目录。

    2026-11-26 cjh 发现：文件对话框关掉后，窗口左边还挂着一个
    「IES 导入和属性」向导（FinishPage / CancelPage + 尺寸与配光字段）。
    老代码到文件对话框就收工并报 ok，于是向导一直等人工点击，
    保存出来的工程什么都没变——这才是"新型号导不进去"的真因。
    """
    t = _src(LUMINAIRE_PS1)
    assert "FinishPage" in t, "必须去找向导的完成按钮"
    assert "lum-import-finish" in t, "完成这一步要有独立回执"
    # 事件顺序：文件对话框 -> 完成向导 -> 只导入模式收尾
    i_dlg = t.find("ImportLuminaire")
    i_fin = t.find("'FinishPage'")
    i_req = t.find("lum-import-requested")
    assert 0 < i_dlg < i_fin < i_req, "顺序必须是 打开文件 -> 完成向导 -> 收尾"


def test_ps1_does_not_fail_when_no_wizard_appears() -> None:
    """目录里已有该产品时 evo 会去重、不弹向导，这不是失败。

    实测：第二次导入同一份 IES 得到 `wizard-not-found`，紧接着却能落下一盏
    名为 `NVC PROBE_IMPORT_002.IES` 的灯。把这种情况判失败会打断本来可用的流程。
    """
    t = _src(LUMINAIRE_PS1)
    assert "fail 'wizard-not-found'" not in t, "无向导不能判失败"
    assert "wizard=none" in t, "要如实说是「没有向导（已在目录里）」"


def test_ps1_popup_filter_uses_the_measured_frame() -> None:
    """弹窗过滤不能用 MainWindowHandle：WMI 启动时它指向 76x35 辅助窗口。

    后果不是找不到控件这么轻——真主窗口会被当成弹窗，Close-Popups 会对它
    发 WM_CLOSE，等于自己把 DIALux 关掉。
    """
    t = _src(LUMINAIRE_PS1)
    assert "$hFrame" in t, "必须先量出真正的 frame 句柄"
    assert "$h -eq [IntPtr]$proc.MainWindowHandle" not in t, \
        "弹窗过滤里不许再出现 MainWindowHandle"


def test_import_action_accepts_target_pid() -> None:
    """多实例时必须能指定进程，否则会操作到别的工程上。"""
    sig = inspect.signature(import_luminaire)
    assert "target_pid" in sig.parameters, "import_luminaire 必须支持 target_pid"
    src = (Path(__file__).resolve().parent.parent
           / "src" / "executor" / "uia" / "luminaire.py").read_text(encoding="utf-8")
    seg = src[src.find("def import_luminaire"):]
    seg = seg[:seg.find("def place_luminaires")]
    assert '"-TargetPid"' in seg


def test_ps1_brings_dialux_to_foreground() -> None:
    """坐标类点击会被挡在前面的窗口吃掉，导入前必须把 DIALux 置前。

    2026-12-08 cjh 提醒：用户开着别的窗口再正常不过，驱动若没有置前，
    落到画布上的坐标点击会被挡在前面的窗口吞掉。纯 UIA 控件操作不受遮挡
    影响，但置前是坐标类动作的前置条件，必须钉在脚本里。
    """
    t = _src(LUMINAIRE_PS1)
    assert "SetForegroundWindow" in t, "导入驱动没有把 DIALux 置前"
    assert "AttachThreadInput" in t, "SetForegroundWindow 需要 AttachThreadInput 兜底"
    assert "lum-foreground" in t, "置前结果要有回执（set=True/False），否则无法验证是否生效"


def test_ps1_import_marks_each_menu_action() -> None:
    """菜单交互每步都要有 Mark 打点与分步回执，卡住时才能指认现场。

    2026-12-08 实测：点「文件 → 导入灯具」挂起 150 s，`lum-clean` 之后零 STEP，
    既不知道死在哪一步，也没有打点文件可读。补上 Mark + `lum-menu` 分步回执，
    下次真机卡住就能定位到具体是 find / expand / invoke 哪一步没返回。
    """
    t = _src(LUMINAIRE_PS1)
    assert "[string]$StatePath" in t, "没有 StatePath 参数"
    assert "function Mark" in t, "没有 Mark 打点函数"
    assert "Mark 'import.file-find'" in t, "菜单 find 前没有打点"
    assert "Mark 'import.item-invoke'" in t, "菜单 Invoke 前没有打点"
    assert "'lum-menu'" in t, "菜单每步没有独立回执"


def test_import_luminaire_wires_state_path_and_reads_mark() -> None:
    """动作层要把 StatePath 传下去，超时回执里带上「最后一步」。"""
    src = (Path(__file__).resolve().parent.parent
           / "src" / "executor" / "uia" / "luminaire.py").read_text(encoding="utf-8")
    seg = src[src.find("def import_luminaire"):]
    seg = seg[:seg.find("def replace_luminaires")]
    assert '"-StatePath"' in seg, "import_luminaire 没有把 StatePath 传给驱动"
    assert "def _read_mark" in src, "没有读打点文件的入口"


def test_import_stf_action_accepts_target_pid() -> None:
    """STF 导入（建壳）也要按 pid 定位窗口。

    2026-12-09 真机：WMI 拉起的 DIALux，import_stf 的驱动仍按名 + MainWindowHandle
    找窗口，报 `main-window-not-found`；其它驱动早已支持 -TargetPid，唯独这条
    建壳通道漏了。此测试钉住：run_import 透传 target_pid、real_action 透传、
    dialux_driver.ps1 有 TargetPid 参数且按「最大顶层窗口」定位。
    """
    drv = (Path(__file__).resolve().parent.parent
           / "src" / "executor" / "uia" / "driver.py").read_text(encoding="utf-8")
    seg = drv[drv.find("def run_import"):drv.find("def succeeded")]
    assert "target_pid" in seg, "run_import 没有 target_pid 参数"
    assert '"-TargetPid"' in seg, "run_import 没有把 -TargetPid 传给驱动"

    ra = (Path(__file__).resolve().parent.parent
          / "scripts" / "real_action.py").read_text(encoding="utf-8")
    seg2 = ra[ra.find("def _ch_import_stf"):ra.find("def _ch_place_luminaires")]
    assert 'params.get("target_pid")' in seg2, "_ch_import_stf 没有透传 target_pid"

    t = _src(UIA / "dialux_driver.ps1")
    assert "[int]$TargetPid" in t, "dialux_driver.ps1 没有 TargetPid 参数"
    assert "mainArea" in t, "dialux_driver.ps1 没有按最大顶层窗口定位"
