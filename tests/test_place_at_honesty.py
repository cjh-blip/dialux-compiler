"""落灯回执的诚信约束。

这些用例全部来自 2026-11-26 的真机误报：每一步都"报成功"，落地却是别的东西
或者什么都没发生。静态钉子用来防止回退。
"""
from pathlib import Path

PLACE_PS1 = (Path(__file__).resolve().parent.parent
             / "src" / "executor" / "uia" / "place_luminaire_at.ps1")


def _src() -> str:
    return PLACE_PS1.read_text(encoding="utf-8")


def test_emit_writes_to_stdout_not_the_pipeline() -> None:
    """Emit 不能走管道：否则函数的返回值被 STEP 字符串污染。

    2026-11-26 实测：SelectPrototype 里既 Emit 又 return，调用方拿到的是
    ("STEP catalog fail ...", $false) 这样的数组，在带管道的语言语义里恒为真。
    后果——请求一个不存在的型号，仍然照落一盏，用的是目录里当前选中的型号
    （实测落下的是 "Opple LEDPanelRc-..."）。选型失败被静默吞掉。
    """
    t = _src()
    body = t[t.find("function Emit"):t.find("function Fail")]
    assert "[Console]::Out.WriteLine" in body, "Emit 必须直写 stdout"
    assert "Write-Output" not in body, "Emit 不能进管道，否则返回值被污染"


def test_catalog_success_is_status_ok() -> None:
    """回执状态只认 ok/fail，'selected' 会被下游当成失败。"""
    t = _src()
    assert "Emit 'catalog' 'selected'" not in t
    assert "Emit 'catalog' 'ok'" in t


def test_not_saving_is_not_reported_as_failure() -> None:
    """不保存是调用方的选择，不该出现在失败回执里。"""
    t = _src()
    assert "Emit 'save' 'skipped'" not in t
    assert "skipped(no -Save switch)" in t
    i = t.find("} else {", t.find("# ---------------- save"))
    seg = t[i:i + 120]
    assert "'ok'" in seg


def test_place_done_reports_placed_not_planned() -> None:
    """收尾必须报真正落下的盏数：两者不等时正是出问题的时候。"""
    t = _src()
    assert 'placed=" + $placedCount' in t
    assert "$placedCount = $placedCount + 1" in t


def test_failed_unit_stops_before_drawing() -> None:
    """选型失败必须 continue，不许继续点画布。"""
    t = _src()
    i = t.find("prototype-select-failed")
    assert i > 0
    seg = t[i:i + 160]
    assert "continue" in seg, "选型失败必须跳过这一盏"


def test_frame_lookup_ignores_the_helper_window() -> None:
    """主窗口要按面积取最大，不能靠 MainWindowHandle 认。

    按名启动时系统可能把 76x35 的辅助窗口当主窗口，于是子孙控件全部找不到
    （表现是 btn-missing），而且弹窗过滤会把真窗口当弹窗关掉。
    """
    t = _src()
    assert "$TargetPid" in t, "必须支持显式指定进程"
    assert "$bestArea" in t, "要按面积挑最大的顶层元素"
    # 句柄要取「量出来的那个窗口」，MainWindowHandle 只能当兜底
    i = t.find("$hMain = [IntPtr]::Zero")
    assert i > 0, "hMain 应先置零，再从量出来的窗口取"
    seg = t[i:i + 220]
    assert "NativeWindowHandle" in seg, "hMain 应优先取 $main 的句柄"
    # MainWindowHandle 只允许出现在「按名找进程」和「兜底」这两处
    uses = [ln for ln in t.splitlines()
            if "MainWindowHandle" in ln and not ln.lstrip().startswith("#")]
    for ln in uses:
        assert ("Where-Object" in ln or "$hMain" in ln), f"不该这样用 MainWindowHandle: {ln.strip()}"
