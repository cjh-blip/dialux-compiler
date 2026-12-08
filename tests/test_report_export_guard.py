"""报表产物闸的离线测试：不碰 DIALux，也不起 PowerShell。

被钉住的缺陷（2026-12-08 真机实证）：``real_action.py export_report`` 六步全绿、回执
``{"ok": true, "text_chars": 1, "pages": 0}``，而落盘产物是 1 页 / 42 字符 / 2 张栅格图
——只有封面（日期 / 2026/10/10 / Created with DIALux / step2_v2）。

四条约束各自一条用例：
- 只有封面的 PDF 必须失败，理由说“疑似只打印了封面”并报出实际页数/字符数；
- 多页有正文的 PDF 必须通过；
- 打不开的 PDF 必须给出**另一种**理由，且不抛；
- 打印段本身失败时不许再记一条产物失败（两段可辨），成功路径的步骤序列不变。
"""
from __future__ import annotations

import io
import re

import pytest

from src.executor.uia import report as report_mod
from src.executor.uia.report import (
    ARTIFACT_SETTLE_S as SETTLE_DEFAULT,
    ARTIFACT_STEP_NAME,
    MIN_ARTIFACT_CHARS,
    MIN_ARTIFACT_PAGES,
    check_report_artifact,
    export_report,
    exported_ok,
)

fitz = pytest.importorskip("fitz")  # PyMuPDF；缺失时跳过本文件

# 真机封面原文：1 页，42 个字符（不含尾部换行）
COVER = "日期\n2026/10/10\nCreated with DIALux\nstep2_v2"

# 真实报表的样子：多页，文本层里是成片的表和数字（纯 ASCII，不赌内置字体排 CJK）
BODY = [
    "DIALux report / calculation summary / room 1 / maintenance 0.80 / reflect 0.70 0.50 0.20",
    "points " + " ".join(f"P{i}={i * 7}lx" for i in range(1, 41)),
]

PRINT_OK = (
    "STEP report-mode ok via=fake\n"
    "STEP report-print ok\n"
    "STEP report-printer ok\n"
    "STEP report-save ok path=fake\n"
    "STEP report-wait ok bytes=1\n"
    "STEP report-done ok\n"
)
PRINT_STEPS = ["report-mode", "report-print", "report-printer",
               "report-save", "report-wait", "report-done"]


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch):
    """判据行为不变，只把「等落盘 / 等空页」的超时归零，套件不因等文件变慢。"""
    monkeypatch.setattr(report_mod, "ARTIFACT_SETTLE_S", 0.0)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_S", 0.0)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_BUDGET_S", 0.0)


def _pdf(path, texts):
    """用 PyMuPDF 现造一个 PDF（不往仓库里放 27MB 的样本）。

    走 textbox 让它自动折行：一行太长会被页面宽度截掉，字符数就不再是我写进去的。
    """
    doc = fitz.open()
    for text in texts:
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(56, 56, 540, 760), text, fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


def _fake_popen(monkeypatch, tmp_path, lines):
    """把 PowerShell 子进程换成一段预先录好的 stdout：离线、确定性、不执行任何东西。

    REPORT_PS1 只需存在（export_report 只查存在，内容由被替换的 Popen 决定）。
    """
    class _Proc:
        def __init__(self, cmd, stdout=None, stderr=None, **kw):
            self.cmd = cmd
            self.stdout = io.BytesIO(lines.encode("utf-8"))
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(report_mod.subprocess, "Popen", _Proc)
    ps1 = tmp_path / "report.ps1"
    ps1.write_text("# fake\n", encoding="utf-8")
    monkeypatch.setattr(report_mod, "REPORT_PS1", ps1)
    return _Proc


# ---------------------------------------------------------------- 判据本身

def test_cover_only_pdf_fails_and_says_what_came_out(tmp_path):
    pdf = _pdf(tmp_path / "cover.pdf", [COVER])

    ok, detail = check_report_artifact(pdf)

    assert not ok
    assert "疑似只打印了封面" in detail
    assert re.search(r"PDF 只有 1 页 / \d+ 个字符", detail), detail


def test_real_report_pdf_passes(tmp_path):
    pdf = _pdf(tmp_path / "body.pdf", BODY)

    ok, detail = check_report_artifact(pdf)

    assert ok, detail
    assert "PDF 2 页" in detail


def test_corrupt_pdf_fails_with_distinct_reason_and_does_not_raise(tmp_path):
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"this is not a pdf\n\x00\x01\x02" * 40)

    ok, detail = check_report_artifact(pdf)   # 不抛

    assert not ok
    assert "打不开" in detail
    assert "疑似只打印了封面" not in detail, "打不开与内容太少必须是两种理由"


def test_zero_page_pdf_fails_as_unfinished_not_as_cover(tmp_path):
    """能被解析但一页都没有：这是「没写完」，不是「只有封面」，两者理由要分开。

    有效 PDF 不可能是 0 页（PyMuPDF 拒绝保存），所以这条只覆盖写者状态；
    文案不得再把 0 页说成「空文档」——那是对内容下结论，证据却只有进度。
    """
    pdf = tmp_path / "empty.pdf"
    pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\ngarbage garbage")

    ok, detail = check_report_artifact(pdf)

    assert not ok
    assert "一直没写完" in detail
    assert "空文档" not in detail, "0 页是写者状态，不许再说成「文档里没有内容」"


# --------------------------------------------- 0 页 = 「没写完」，不是「没内容」

class _FakePage:
    def __init__(self, text):
        self._text = text

    def get_text(self):
        return self._text


class _FakeDoc:
    """只实现 check_report_artifact 用到的那几个成员：page_count / 迭代 / 上下文管理。"""

    def __init__(self, pages, text="正文" * 200):
        self.page_count = pages
        self._pages = [_FakePage(text) for _ in range(pages)]

    def __iter__(self):
        return iter(self._pages)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _stub_fitz_open(monkeypatch, page_counts):
    """按调用次序给页数（序列用完重复最后一个）；返回调用计数器。"""
    calls = {"n": 0}

    def _open(path, *a, **kw):
        calls["n"] += 1
        return _FakeDoc(page_counts[min(calls["n"] - 1, len(page_counts) - 1)])

    monkeypatch.setattr(fitz, "open", _open)
    return calls


def test_zero_pages_then_pages_is_retried_not_reported_empty(monkeypatch, tmp_path):
    """spooler 中途停顿（实测 14.4MB→41.6MB）：0 页是还没写完，重试到有页就该通过。"""
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_S", 0.0)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_BUDGET_S", 5.0)
    pdf = tmp_path / "slow.pdf"
    pdf.write_bytes(b"%PDF-1.7 partial" * 10)
    calls = _stub_fitz_open(monkeypatch, [0, 0, 0, 2])

    ok, detail = check_report_artifact(pdf)

    assert ok, detail
    assert calls["n"] == 4, f"应当重试到第 4 次才拿到页面，实际 {calls['n']}"
    assert "PDF 2 页" in detail


def test_permanently_zero_page_pdf_still_fails_as_empty(monkeypatch, tmp_path):
    """真空白仍然失败，而且看得出来它重试过（不是读一次就下结论）。"""
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_S", 0.01)
    monkeypatch.setattr(report_mod, "ARTIFACT_EMPTY_RETRY_BUDGET_S", 0.2)
    pdf = tmp_path / "empty.pdf"
    pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n")
    calls = _stub_fitz_open(monkeypatch, [0])

    ok, detail = check_report_artifact(pdf)

    assert not ok
    assert "一直没写完" in detail
    assert "空文档" not in detail, "0 页是写者状态，不许再说成「文档里没有内容」"
    assert calls["n"] > 1, "预算内应当重试，不是读一次就判空"
    assert calls["n"] < 200, "重试必须有界"


def test_missing_pdf_fails_with_distinct_reason_and_does_not_raise(tmp_path):
    ok, detail = check_report_artifact(tmp_path / "never.pdf")

    assert not ok
    assert "未落盘" in detail


def test_settle_is_armed_and_bounded():
    """落盘是异步的（实证：report-wait 报 13.9MB 时文件还在长到 27MB），要等但必须封顶。"""
    assert 0 < SETTLE_DEFAULT <= 1.0
    assert 1 <= report_mod.ARTIFACT_SETTLE_ROUNDS <= 20
    assert MIN_ARTIFACT_PAGES >= 2 and MIN_ARTIFACT_CHARS >= 100


def test_exported_ok_accepts_one_trailing_artifact_note():
    """产物闸是收尾附注：“末步 report-done 且全 ok”的原语义必须保住。"""
    from src.executor.uia.driver import StepEvent

    def step(name, ok=True):
        return StepEvent(name, name, ok, "", 0.0)

    assert exported_ok([step("report-done")])
    assert exported_ok([step("report-done"), step(ARTIFACT_STEP_NAME)])
    assert not exported_ok([step("report-done"), step(ARTIFACT_STEP_NAME, ok=False)])
    assert not exported_ok([step(ARTIFACT_STEP_NAME)])          # 没有 report-done
    assert not exported_ok([step("report-mode")])


# ------------------------------------------------- export_report 的接线

def test_cover_only_export_is_artifact_failure_not_print_failure(monkeypatch, tmp_path):
    """打印段全绿 + 空产物：失败算 ARTIFACT 的账，六步打印仍然如实记 ok，且不抛。"""
    _fake_popen(monkeypatch, tmp_path, PRINT_OK)
    pdf = _pdf(tmp_path / "out.pdf", [COVER])
    seen = []

    events = export_report(pdf, on_step=seen.append)

    print_leg = [e for e in events if e.name in PRINT_STEPS]
    assert [e.name for e in print_leg] == PRINT_STEPS
    assert all(e.ok for e in print_leg), "打印段本身没失败，别把账记到它头上"

    last = events[-1]
    assert last.name == ARTIFACT_STEP_NAME
    assert not last.ok
    assert "疑似只打印了封面" in last.detail
    assert seen[-1].name == ARTIFACT_STEP_NAME and not seen[-1].ok
    assert not exported_ok(events), "空产物不得被当成导出成功"


def test_real_report_export_still_succeeds(monkeypatch, tmp_path):
    """成功路径不变：六个打印步之后多一条通过的产物校验，其余照旧。"""
    _fake_popen(monkeypatch, tmp_path, PRINT_OK)
    pdf = _pdf(tmp_path / "out.pdf", BODY)

    events = export_report(pdf)

    assert [e.name for e in events] == PRINT_STEPS + [ARTIFACT_STEP_NAME]
    assert exported_ok(events)
    assert events[-1].detail.startswith("PDF 2 页")


def test_print_failure_is_not_double_reported(monkeypatch, tmp_path):
    """打印段自己失败时不再记产物失败：两段各报各的。"""
    _fake_popen(monkeypatch, tmp_path, "STEP report-mode fail no-window-process\n")

    events = export_report(tmp_path / "out.pdf")

    assert [e.name for e in events] == ["report-mode"]
    assert not events[0].ok
    assert events[0].detail == "no-window-process"
    assert not exported_ok(events)
