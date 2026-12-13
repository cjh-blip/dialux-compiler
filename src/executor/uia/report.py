"""报表导出通道：DIALux 报表 → 打印到 PDF → 提取文本层。

分两段，边界清楚：

1. **打印段**（UIA，需 DIALux 在场）：``report.ps1`` 驱动「报表模式 → 打印 →
   Microsoft Print to PDF → 保存」，产出 PDF。
2. **文本层段**（纯 Python，可离线）：PyMuPDF 从 PDF 提取文本层——这是结果包
   抽取器的输入（2026-10-08 用 2 页版 / 29 页版双样本验证过可行）。
3. **产物闸**（纯 Python，紧跟打印段）：页数 / 文本层字符数低于下限＝打出来的不是一份
   完整报表，按 ``report-artifact`` 失败上报（ARTIFACT 的账，不是打印失败），也不抛。
   0 页单独算：那是**没写完**（打印段与 spooler 的进度问题，见
   ``ARTIFACT_EMPTY_RETRY_BUDGET_S``），不是「文档里没有内容」。
   2026-12-08 真机六步全绿、产物只有封面却回执 ok=true 的缺陷在这里收口。

用法::

    from src.executor.uia.report import export_report, extract_text_layer
    events = export_report("build/reports/run.pdf")     # 需要 DIALux
    text = extract_text_layer("build/reports/run.pdf")  # 不需要

⚠️ 打印段（UIA）截至 2026-10-09 **未做真机验证**——脚本结构按 ``ugr.ps1``
同款契约写成，控件识别走 $Id 逃生舱 + 名称扫描兜底，首次真机跑时需校准。
文本层段已由既有样本验证。
"""
from __future__ import annotations

import logging
import queue as _queue
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional

from .driver import StepEvent, _parse
from src.core.env import NO_WINDOW, powershell_exe, resource_path

logger = logging.getLogger(__name__)

REPORT_PS1 = resource_path("src/executor/uia/report.ps1")
REPORT_SAVEAS_PS1 = resource_path("src/executor/uia/report_saveas.ps1")

_REPORT_STEPS = {
    "report-mode": "切到报表模式",
    "report-render": "渲染完整报表",
    "report-saveas-menu": "打开另存为 PDF",
    "report-pdf-options": "确认 PDF 导出选项",
    "report-open": "打开报表预览",
    "report-print": "触发打印",
    "report-printer": "确认 PDF 打印机",
    "report-save": "写入输出路径",
    "report-wait": "等待 PDF 落盘",
    "report-done": "完成",
}

DEFAULT_REPORT_DIR = "build/reports"

# 缺陷 7（报表模式切不中）的补救路径 —— 2026-10-29 Mac 审阅定案。实现全在
# report.ps1（那边只能写 ASCII 注释），判据一个字没动：print_btn==1 仍是唯一
# 过闸条件，补救只跑在失败路径上。
#   ① 失败前先把焦点切回主窗口，再发 ESC 复位。顺序是硬要求：焦点若还在某个
#      对话框上，ESC 关掉的是那个对话框而不是当前工具，复位就变成带副作用的
#      空动作。焦点抢不回来（模态框仍在前台）时只记 escskip=focus-not-main、
#      不发 ESC，不隔着模态框点东西。
#   ② 每轮重读 modebar（容器 / TabItem 集合 / 选中页 / 打印按钮）再判断，不拿
#      点击前读到的旧状态当依据；最终判决用的是判决前最后一次 ById 的读数。
#   ③ 按名字重试：只在 element Name / AutomationId 里找带「报表」词的元素，
#      3 轮为上限，动作用 Invoke / SelectionItem.Select，绝不按屏幕坐标点。
#      ResultMode 明确排除（选它=切到计算页，第八批已经吃过三枪）。用尽即如实
#      失败，失败码里带 modebar2= / esc= / escskip= / retry= / act= / name= 现场。

# Thirteenth batch (twelfth shot: all three inner timeouts silent 4/4 -- the
# watcher inside ps1 could not testify why it never fired). External observer's
# judgment line: STAGE breadcrumb lines are appended by the ps1 MAIN thread at
# every transition; if the newest one is older than this while stdout is
# silent, python -- the only observer living outside the suspected component --
# emits printer-step-hang-timeout itself and kills the child. 45s is three
# times the longest single bounded wait inside the step (Wait-Dialog 15s), so
# a healthy run can never trip it; it is still 13x before the 600s shell
# watchdog. Contract-pinned in tests.
HB_STALE_S = 45


def _read_crumb(crumb_path: str | Path) -> dict:
    """解析面包屑文件：取最后一条 ``STAGE``（主线程心跳）与 ``TARGET`` 行。

    行格式（ps1 侧 C# 追加，UTF-8）：``KIND <epoch-ms> payload``。
    文件缺失/行损坏返回全 ``None``——调用方按“无可观察”处理，不误判。
    """
    info: dict = {"stage": None, "stage_ms": None, "target": None}
    try:
        text = Path(crumb_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return info
    for ln in text.splitlines():
        parts = ln.split(" ", 2)  # kind epoch-ms payload
        if len(parts) != 3:
            continue
        kind, ms_s, payload = parts
        try:
            ms = int(ms_s)
        except ValueError:
            continue
        if kind == "STAGE":
            info["stage_ms"] = ms
            info["stage"] = payload[6:] if payload.startswith("stage=") else payload
        elif kind == "TARGET":
            info["target"] = payload[7:] if payload.startswith("target=") else payload
    return info


def _external_hang_detail(
    crumb_path: str | Path,
    started: float,
    now: Optional[float] = None,
) -> Optional[str]:
    """心跳陈旧判定：返回 ``printer-step-hang-timeout`` 失败 detail，None=继续等。

    两种“停”都是信号：有 STAGE 行但超龄 = 主线程卡在 ``stage=`` 那一步；
    完全没有 STAGE 行且过了预算 = 面包屑未布防（H1 的运行实证位）。
    ``watchdog-source=python-external`` 是产码方标识，ps1 自产码无此尾追字段。
    """
    now = time.time() if now is None else now
    elapsed_ms = max(0, int((now - started) * 1000))
    info = _read_crumb(crumb_path)
    if info["stage_ms"] is not None:
        age_ms = max(0, int(now * 1000) - info["stage_ms"])
        if age_ms < HB_STALE_S * 1000:
            return None
        stage = info["stage"] or "unknown"
        last_hb = str(info["stage_ms"])
        crumb_state = "exists"
    else:
        if elapsed_ms < HB_STALE_S * 1000:
            return None
        stage = "no-stage-line"
        last_hb = "none"
        crumb_state = "missing" if not Path(crumb_path).exists() else "empty"
    return (
        f"printer-step-hang-timeout stage={stage} "
        f"elapsed={elapsed_ms} "
        f"last-heartbeat-ms={last_hb} heartbeat-age-ms="
        f"{max(0, int(now * 1000) - (info['stage_ms'] or int(started * 1000)))} "
        f"fg=external-unreadable target={info['target'] or 'unknown-external'} "
        f"crumb={crumb_state} watchdog-source=python-external"
    )


def _decode_pipe(raw: bytes) -> str:
    """解码 PowerShell 管道字节行（stdout STEP 与 stderr 日志同口径）。

    根因（2026-10-22 第十批最小复现钉死，非猜测）：PowerShell 5.1 向重定向
    管道写的非 ASCII 字节按**机器 OEM 码表**（中文 Windows＝GBK/cp936），
    而本文件原来以文本模式按 utf-8 + errors='replace' 盲读（text 模式开管道）
    ——第九枪 `ui=` 中文现场因此在读入瞬间变成 U+FFFD 序列（回执文件本体
    EF BF BD，`title` 是 python 自产所以完好；损耗发生在 python 读子进程
    流的解码环节，通道是 stdout，不在 stderr）。

    两路都要会读：ps1 侧头部已声明 ``[Console]::OutputEncoding = UTF8``
    （生效则走 utf-8 快路）；不生效时字节是 GBK——先 utf-8 严格、失败回退
    gbk + replace，两条路都逐字可读、都不抛。见
    tests/test_report_pipe_encoding.py 的往返与复现断言。
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def extract_text_layer(pdf_path: str | Path, *, page_marker: bool = True) -> str:
    """用 PyMuPDF 提取 PDF 文本层；``===== PAGE n =====`` 为页分隔。

    抛 FileNotFoundError 当 PDF 不存在；RuntimeError 当 PyMuPDF 未安装。
    """
    p = Path(pdf_path)
    if not p.exists():
        raise FileNotFoundError(f"PDF 不存在：{p}")
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:  # pragma: no cover - 本机已装
        raise RuntimeError("未安装 PyMuPDF（pip install pymupdf）") from exc

    chunks: List[str] = []
    with fitz.open(p) as doc:
        for i, page in enumerate(doc, start=1):
            if page_marker:
                chunks.append(f"===== PAGE {i} =====")
            chunks.append(page.get_text().strip())
    return "\n".join(chunks).strip() + "\n"


# ---------------------------------------------------------------- 产物闸
# 打印段全绿只证明六个 UIA 步骤走完，不证明报表真的出来了。2026-12-08 真机：六步
# 全 ok、回执 {"ok": true, "text_chars": 1, "pages": 0}，而落盘产物是 1 页 / 42 字符
# / 2 张栅格图——只有封面（日期 / 2026/10/10 / Created with DIALux / 工程名）。
# 判据一句话：PDF 能打开，且 页数 >= MIN_ARTIFACT_PAGES 且文本层 >= MIN_ARTIFACT_CHARS
# 字符；低于任一 floor 即判产物失败，detail 报出实际产出了什么。
# 下限不是猜的：2026-10-08 验证过的真实报表是 2 页版与 29 页版；封面恒为 1 页、几十
# 个字符，与两个下限都差着一截。
MIN_ARTIFACT_PAGES = 2
MIN_ARTIFACT_CHARS = 200

# 落盘是异步的：同一跑里 report-wait 报 bytes=13893632 时文件还在长（末态 27MB），
# 紧跟其后读文本层拿到的是半成品（0 页 / 1 字符）。判据不能去判半成品，先等大小稳定。
ARTIFACT_SETTLE_S = 0.3
ARTIFACT_SETTLE_ROUNDS = 10          # 上限 ~3s；大小连续两轮不变就提前收手

# 0 页 ≠ 没内容：打印到 PDF 时 spooler 会在中途停顿。2026-12-08 真机实证——校验读到的
# 那一刻文件是 14,417,920 B，末态 41,576,521 B / 4 页；半截文件被 PyMuPDF 数成 0 页，
# 于是「产物是好的」被报成「空」。而 PyMuPDF 拒绝保存 0 页 PDF（cannot save with zero
# pages），所以 0 页只可能是**文件还没收尾**，不是文档属性。旧文案因此改名：0 页先当
# "还没写完"，有界重试同一个文件，预算用尽才判「一直没写完」。
ARTIFACT_EMPTY_RETRY_S = 0.5
ARTIFACT_EMPTY_RETRY_BUDGET_S = 60.0

ARTIFACT_STEP_NAME = "report-artifact"
ARTIFACT_STEP_TITLE = "报表产物校验"


def _settled_size(p: Path) -> Optional[int]:
    """等文件大小连续两轮不变，返回最后读到的大小；始终读不到返回 None。

    只为避开“写到一半”的读数（见 ARTIFACT_SETTLE_S 的实证），不验证内容。
    """
    last: Optional[int] = None
    for _ in range(ARTIFACT_SETTLE_ROUNDS):
        try:
            size: Optional[int] = p.stat().st_size
        except OSError:
            size = None
        if size is not None and size == last:
            return size
        last = size
        time.sleep(ARTIFACT_SETTLE_S)
    return last


def check_report_artifact(
    pdf_path: str | Path,
    *,
    min_pages: int = MIN_ARTIFACT_PAGES,
    min_chars: int = MIN_ARTIFACT_CHARS,
) -> tuple:
    """打印段之后再看产物本身：返回 ``(ok, detail)``，**绝不抛**。

    detail 在成功时报页数与字符数，失败时说清实际产出了什么（调用方据此判断该重跑
    打印还是去看渲染）。分三种失败，彼此可区分：文件没落盘 / 打不开 / 内容太少。

    读到 0 页时**先当作还没写完**，不代表文档里没有内容：在
    ``ARTIFACT_EMPTY_RETRY_BUDGET_S`` 预算内每次重开文件再数一遍（见上面 spooler
    停顿的实证）。预算用尽还是 0 页才报「一直没写完」——有效 PDF 不可能是 0 页
    （PyMuPDF 拒绝保存），所以这一支只覆盖「打印段报了完成、文件却没被收尾」；
    「从没写出来」仍由未落盘那一支负责，两者不混。
    """
    p = Path(pdf_path)
    size = _settled_size(p)
    if size is None:
        return False, f"PDF 未落盘：{p}（打印段报完成，但文件不存在）"
    try:
        import fitz  # PyMuPDF
    except ImportError:  # pragma: no cover - 本机已装
        return False, "无法校验产物：未安装 PyMuPDF，不能判断 PDF 里有没有报表内容"
    deadline = time.monotonic() + ARTIFACT_EMPTY_RETRY_BUDGET_S
    while True:
        try:
            with fitz.open(p) as doc:
                pages = doc.page_count
                chars = sum(len(page.get_text().strip()) for page in doc)
        except Exception as exc:  # noqa: BLE001 - 未读性缺陷要如实上报，不能炸掉调用方
            return False, (
                f"PDF 打不开（文件损坏或不是 PDF）：{type(exc).__name__}: {exc}"
                f"；大小 {size} B：{p}"
            )
        if pages > 0 or time.monotonic() >= deadline:
            break
        time.sleep(ARTIFACT_EMPTY_RETRY_S)
        try:                                  # 文件还在长：报出去的大小用当前值
            size = p.stat().st_size
        except OSError:
            pass
    if pages == 0:
        # 与“只有封面”分开报：0 页是「文件没被收尾」，不是「报表里没有内容」——
        # 有效 PDF 不可能是 0 页，所以这是写者状态，不是文档属性。
        return False, (
            f"PDF 一直没写完（0 页 / {chars} 个字符）：重试 "
            f"{ARTIFACT_EMPTY_RETRY_BUDGET_S:g} s 内始终读不到页面；"
            f"打印段报了完成，但文件没有收尾：{p}"
        )
    if pages < min_pages or chars < min_chars:
        return False, (
            f"PDF 只有 {pages} 页 / {chars} 个字符，疑似只打印了封面"
            f"（判据：>= {min_pages} 页且文本层 >= {min_chars} 字符；"
            f"文件 {size} B：{p}）"
        )
    return True, f"PDF {pages} 页 / {chars} 字符（{size} B）"


def _run_report_ps1(
    cmd: list[str],
    out: Path,
    crumb: Path,
    stderr_path: Path,
    *,
    timeout_s: int,
    cancel_check: Optional[callable],
    on_step: Optional[callable],
    hang_step: str = "report-printer",
) -> List[StepEvent]:
    """公共 PowerShell 报表子进程执行器（pump + 心跳看门狗 + 产物闸）。"""
    events: List[StepEvent] = []
    started = time.time()
    try:
        sf = open(stderr_path, "wb")
    except OSError as exc:
        raise RuntimeError(f"开不了 ps1 stderr 落盘文件：{exc}") from exc
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=sf,
            **NO_WINDOW,
        )
    except OSError as exc:
        sf.close()
        raise RuntimeError(f"起不了 PowerShell：{exc}") from exc
    # stderr 直接沉到文件（子进程持有自己的句柄，父侧即关）：第十/十一枪的
    # 结构性盲区（只在 stdout EOF 后才读 + 壳层超时直接丢弃）不复存在——
    # ps1 挂死时它最后报的任何 PowerShell 错误已经在磁盘上。
    sf.close()

    assert proc.stdout is not None
    # 泵线程：stdout 行进队列，主循环才能在“没有行到达”时轮询面包屑——
    # 一个阻塞的读者自己观察不到任何东西（第十二枪的教训）。
    line_q: "_queue.Queue[Optional[bytes]]" = _queue.Queue()

    def _pump() -> None:
        try:
            for raw in proc.stdout:
                line_q.put(raw)
        finally:
            line_q.put(None)

    threading.Thread(target=_pump, daemon=True, name="report-ps1-stdout").start()

    cancelled = False
    while True:
        try:
            raw_line = line_q.get(timeout=1.0)
        except _queue.Empty:
            # 无 stdout 进展：外部观察者看主线程心跳（HB_STALE_S 契约阈值）
            if cancel_check is not None and cancel_check():
                proc.kill()
                cancelled = True
                logger.warning("收到停止请求，报表导出中止")
                break
            detail = _external_hang_detail(crumb, started)
            if detail is not None and proc.poll() is None:
                ev = StepEvent(
                    name=hang_step,
                    title=_REPORT_STEPS.get(hang_step, hang_step),
                    ok=False,
                    detail=detail,
                    progress=min(100.0, len(events) / len(_REPORT_STEPS) * 100.0),
                )
                events.append(ev)
                logger.error("[%5.1f%%] %s 失败（%s）", ev.progress, ev.title, detail)
                if on_step is not None:
                    on_step(ev)
                proc.kill()
                logger.error("外部观察者判挂并杀进程（watchdog-source=python-external）；"
                             "面包屑 %s，stderr 落盘 %s", crumb, stderr_path)
                break
            continue
        if raw_line is None:
            break
        line = _decode_pipe(raw_line)
        if cancel_check is not None and cancel_check():
            proc.kill()
            cancelled = True
            logger.warning("收到停止请求，报表导出中止")
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("报表输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        ev = StepEvent(
            name=name,
            title=_REPORT_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, len(events) / len(_REPORT_STEPS) * 100.0),
        )
        events.append(ev)
        logger.info(
            "[%5.1f%%] %s %s%s",
            ev.progress,
            ev.title,
            "OK" if ok else "失败",
            f"（{detail}）" if detail else "",
        )
        if on_step is not None:
            on_step(ev)
        if not ok:
            break

    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("报表驱动超时 %ds，已杀掉", timeout_s)
    if stderr_path.exists():
        try:
            logger.warning("ps1 stderr 已落盘 %s（%d bytes）",
                           stderr_path, stderr_path.stat().st_size)
        except OSError:
            pass
    if cancelled:
        events.append(
            StepEvent(
                "cancelled",
                "已停止",
                False,
                "停在报表导出中途",
                events[-1].progress if events else 0.0,
            )
        )
    # 打印/导出段成功才验产物：导出段失败仍是导出段的账，这里不重复记一条（两段各自可辨）。
    if not cancelled and exported_ok(events):
        art_ok, art_detail = check_report_artifact(out)
        ev = StepEvent(
            name=ARTIFACT_STEP_NAME,
            title=ARTIFACT_STEP_TITLE,
            ok=art_ok,
            detail=art_detail,
            progress=100.0,
        )
        events.append(ev)
        logger.log(
            logging.INFO if art_ok else logging.ERROR,
            "[100.0%%] %s %s（%s）",
            ARTIFACT_STEP_TITLE,
            "OK" if art_ok else "失败",
            art_detail,
        )
        if on_step is not None:
            on_step(ev)
    return events


def export_report_saveas(
    pdf_path: str | Path,
    *,
    process_name: str = "DIALux_x64",
    timeout_s: int = 180,
    wait_timeout_s: int = 60,
    render_full: bool = True,
    render_timeout_s: int = 30,
    target_pid: int = 0,
    saveas_menu_id: str = "",
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
) -> List[StepEvent]:
    """驱动 DIALux 14.1 原生「另存为 → PDF」通道导出矢量 PDF（含完整渲染可选）。"""
    if not REPORT_SAVEAS_PS1.exists():
        raise FileNotFoundError(f"原生另存为脚本缺失：{REPORT_SAVEAS_PS1}")

    out = Path(pdf_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(REPORT_SAVEAS_PS1),
        "-PdfPath", str(out),
        "-ProcessName", process_name,
        "-WaitTimeoutMs", str(int(wait_timeout_s * 1000)),
        "-RenderFull", "1" if render_full else "0",
        "-RenderTimeoutMs", str(int(render_timeout_s * 1000)),
    ]
    if target_pid and int(target_pid) > 0:
        cmd += ["-TargetPid", str(int(target_pid))]
    if saveas_menu_id:
        cmd += ["-SaveAsMenuId", str(saveas_menu_id)]

    crumb = out.parent / (out.stem + "_saveas_crumb.txt")
    stderr_path = out.parent / (out.stem + "_saveas_stderr.log")
    try:
        crumb.unlink()
    except FileNotFoundError:
        pass
    cmd += ["-BreadCrumbPath", str(crumb)]

    logger.info("报表原生另存驱动启动：%s（面包屑 %s，stderr %s）", out, crumb.name, stderr_path.name)
    return _run_report_ps1(
        cmd,
        out,
        crumb,
        stderr_path,
        timeout_s=timeout_s,
        cancel_check=cancel_check,
        on_step=on_step,
        hang_step="report-save",
    )


def _export_report_print(
    pdf_path: str | Path,
    *,
    process_name: str = "DIALux_x64",
    timeout_s: int = 180,
    wait_timeout_s: int = 60,
    target_pid: int = 0,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
    dump_script: str = "",
    dump_stage: str = "",
    dump_out: str = "",
    **id_overrides: str,
) -> List[StepEvent]:
    """旧打印通道（report.ps1 → Microsoft Print to PDF）。"""
    if not REPORT_PS1.exists():
        raise FileNotFoundError(f"报表驱动脚本缺失：{REPORT_PS1}")

    out = Path(pdf_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(REPORT_PS1),
        "-PdfPath", str(out),
        "-ProcessName", process_name,
        "-WaitTimeoutMs", str(int(wait_timeout_s * 1000)),
    ]
    if target_pid and int(target_pid) > 0:
        cmd += ["-TargetPid", str(int(target_pid))]
    for key, flag in (
        ("report_menu_id", "-ReportMenuId"),
        ("report_tab_index", "-ReportTabIndex"),
        ("print_menu_id", "-PrintMenuId"),
        ("printer_combo_id", "-PrinterComboId"),
        ("save_button_id", "-SaveButtonId"),
        ("file_name_id", "-FileNameId"),
    ):
        val = id_overrides.get(key)
        if val:
            cmd += [flag, str(val)]

    # 诊断暂停钩子（只读）：显式传 dump_script 时，report.ps1 会在 dump_stage
    # （report-mode / printdialog）调 report_page_dump.ps1 落盘证据后退出，不再
    # 打印。默认全空 = 主链行为不变。
    if dump_script:
        cmd += ["-DumpScript", dump_script]
    if dump_stage:
        cmd += ["-PauseAfterStage", dump_stage]
    if dump_out:
        cmd += ["-DumpOutFile", dump_out]

    crumb = out.parent / (out.stem + "_printer_crumb.txt")
    stderr_path = out.parent / (out.stem + "_ps1_stderr.log")
    try:
        crumb.unlink()          # 上一跑的旧心跳会直接误导判定，先清
    except FileNotFoundError:
        pass
    cmd += ["-BreadCrumbPath", str(crumb)]

    logger.info("报表打印驱动启动：%s（面包屑 %s，stderr %s）", out, crumb.name, stderr_path.name)
    return _run_report_ps1(
        cmd,
        out,
        crumb,
        stderr_path,
        timeout_s=timeout_s,
        cancel_check=cancel_check,
        on_step=on_step,
        hang_step="report-printer",
    )


def export_report(
    pdf_path: str | Path,
    *,
    process_name: str = "DIALux_x64",
    timeout_s: int = 180,
    wait_timeout_s: int = 60,
    target_pid: int = 0,
    mode: str = "print",
    render_full: bool = True,
    render_timeout_s: int = 30,
    cancel_check: Optional[callable] = None,
    on_step: Optional[callable] = None,
    dump_script: str = "",
    dump_stage: str = "",
    dump_out: str = "",
    **id_overrides: str,
) -> List[StepEvent]:
    """驱动 DIALux 报表导出为 PDF，并校验文本层页数/字符数。

    参数:
        pdf_path: 目标 PDF 路径（绝对路径；中间目录会自动创建）。
        mode: 导出模式——``"print"``（默认兼容旧打印链 ``report.ps1``）、
            ``"saveas"``（原生「另存为 → PDF」``report_saveas.ps1``）、
            ``"auto"``（优先原生另存为，非取消失败自动降级旧打印链）。
        render_full: 原生另存为前是否渲染完整多页报表（默认 True）。
        render_timeout_s: 完整渲染轮询上限秒数（默认 30）。
        id_overrides: 逃生舱——``report_menu_id`` / ``report_tab_index`` /
            ``print_menu_id`` / ``printer_combo_id`` / ``save_button_id`` /
            ``file_name_id`` / ``saveas_menu_id``。
        cancel_check: 每读一行调用，返回 True 时中止。

    返回: StepEvent 列表；``exported_ok(events)`` 判断是否完好产出。
    """
    m = str(mode or "print").strip().lower()
    if m == "print":
        return _export_report_print(
            pdf_path,
            process_name=process_name,
            timeout_s=timeout_s,
            wait_timeout_s=wait_timeout_s,
            target_pid=target_pid,
            cancel_check=cancel_check,
            on_step=on_step,
            dump_script=dump_script,
            dump_stage=dump_stage,
            dump_out=dump_out,
            **id_overrides,
        )
    if m == "saveas":
        return export_report_saveas(
            pdf_path,
            process_name=process_name,
            timeout_s=timeout_s,
            wait_timeout_s=wait_timeout_s,
            render_full=render_full,
            render_timeout_s=render_timeout_s,
            target_pid=target_pid,
            saveas_menu_id=str(id_overrides.get("saveas_menu_id") or ""),
            cancel_check=cancel_check,
            on_step=on_step,
        )
    if m == "auto":
        events = export_report_saveas(
            pdf_path,
            process_name=process_name,
            timeout_s=timeout_s,
            wait_timeout_s=wait_timeout_s,
            render_full=render_full,
            render_timeout_s=render_timeout_s,
            target_pid=target_pid,
            saveas_menu_id=str(id_overrides.get("saveas_menu_id") or ""),
            cancel_check=cancel_check,
            on_step=on_step,
        )
        if exported_ok(events) or any(e.name == "cancelled" for e in events):
            return events
        fail_reason = next((f"{e.name}: {e.detail}" for e in events if not e.ok), "saveas-failed")
        logger.warning("原生另存为 PDF 失败（%s），自动降级到旧打印通道", fail_reason)
        return _export_report_print(
            pdf_path,
            process_name=process_name,
            timeout_s=timeout_s,
            wait_timeout_s=wait_timeout_s,
            target_pid=target_pid,
            cancel_check=cancel_check,
            on_step=on_step,
            dump_script=dump_script,
            dump_stage=dump_stage,
            dump_out=dump_out,
            **id_overrides,
        )
    raise ValueError(f"不支持的导出 mode={mode!r}（只认 print / saveas / auto）")


def exported_ok(events: List[StepEvent]) -> bool:
    """跑到 report-done 且每一步都 ok；report-done 之后只允许跟一条产物校验。

    2026-12-08 起 ``export_report`` 会在 report-done 之后附一条 ``report-artifact``
    （产物闸）：它必须 ok，且只能是末尾那一条。这样“末步 report-done”的原语义不变，
    空产物也不会被算成打印段的账。
    """
    if not events or not all(e.ok for e in events):
        return False
    names = [e.name for e in events]
    if names[-1] == ARTIFACT_STEP_NAME:
        names = names[:-1]      # 产物闸是收尾附注，不是驱动步骤
    return bool(names) and names[-1] == "report-done"
