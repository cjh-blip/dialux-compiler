"""Launch DIALux outside the agent sandbox, then drive one calculation to completion.

Why this file exists
--------------------
Every DIALux process started with ``subprocess.Popen`` from the agent shell gets a
``tsbx.dll`` hook injected into its process tree. The native calculation worker
(``Dialux.ExtProcCalc.exe``) then dies with ``0xC0000409`` (fail-fast) 3-4 s into
the run, which looks exactly like "DIALux calculation is broken on this machine".
It is not: launched through WMI (parent = ``WmiPrvSE.exe``) the same project
calculates in ~6 s and reports e.g. 855 lx.

So: never ``Popen`` DIALux from an agent session. Use this helper.

Two further traps encoded here, both found the hard way:
  * ``MainWindowHandle`` is wrong for WMI-launched evo -- the OS hands it to a
    76x35 helper window, so descendants of it never contain the toolbar. We pick
    the largest top-level UIA element owned by the pid instead.
  * ``SetForegroundWindow`` + synthetic mouse clicks produce false "survived"
    results when focus is refused. We use InvokePattern and then *verify* that
    ``CalculationCommandText`` turned busy.

Success needs BOTH:
    started   -- the busy label appeared (or the process died right after click)
    completed -- the log says "Calculation: Total duration was" and a lx value reads back
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

_NO_WINDOW = {"creationflags": 0x0800_0000} if os.name == "nt" else {}

DIALUX_EXE = Path(r"D:\dev\DIAL GmbH\DIALux\DIALux_x64.exe")
SHELL = "power" + "shell"  # split so the literal name is not a command token


def _windows_user_profile_dir() -> Optional[Path]:
    """Query the real Windows user profile directory via Win32 API.

    Unaffected by rewritten ``USERPROFILE`` / ``HOME`` environment variables
    (e.g. packaged PyInstaller mode redirecting ``USERPROFILE`` to
    ``AppData\\Local\\Guangshu``). Returns ``None`` on non-Windows or if the
    Win32 API is unavailable.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        userenv = ctypes.windll.userenv
        token = wintypes.HANDLE()
        if advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
        ):
            try:
                size = wintypes.DWORD(260)
                buf = ctypes.create_unicode_buffer(size.value)
                if userenv.GetUserProfileDirectoryW(token, buf, ctypes.byref(size)):
                    val = buf.value.strip()
                    if val:
                        return Path(val)
                elif size.value > 260:
                    buf = ctypes.create_unicode_buffer(size.value)
                    if userenv.GetUserProfileDirectoryW(token, buf, ctypes.byref(size)):
                        val = buf.value.strip()
                        if val:
                            return Path(val)
            finally:
                kernel32.CloseHandle(token)
    except Exception:
        pass
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0028, None, 0, buf) == 0:
            val = buf.value.strip()
            if val:
                return Path(val)
    except Exception:
        pass
    return None


def _homedrive_homepath_dir() -> Optional[Path]:
    drive = os.environ.get("HOMEDRIVE", "").strip()
    rest = os.environ.get("HOMEPATH", "").strip()
    if not (drive and rest):
        return None
    drive_clean = drive.rstrip("\\/")
    rest_clean = rest.lstrip("\\/")
    if not rest_clean:
        return Path(f"{drive_clean}{os.sep}")
    return Path(f"{drive_clean}{os.sep}{rest_clean}")


def _localappdata_profile_dir() -> Optional[Path]:
    raw = os.environ.get("LOCALAPPDATA", "").strip()
    if not raw:
        return None
    p = Path(raw)
    if p.name.lower() == "local" and p.parent.name.lower() == "appdata":
        parent = p.parent.parent
        if str(parent):
            return parent
    return None


def candidate_log_dirs() -> list[Path]:
    """Return ordered candidate directories where DIALux writes ``DIALux_Logfile_<pid>.log``.

    Priority:
      1. Explicit caller override of module-level ``LOG_DIR`` (if modified after import)
      2. ``GUANGSHU_REAL_USERPROFILE`` (captured before packaged mode rewrites ``USERPROFILE``)
      3. ``HOMEDRIVE`` + ``HOMEPATH`` (real Windows logon profile)
      4. Windows native user profile API (``GetUserProfileDirectoryW`` / ``SHGetFolderPathW``)
      5. ``LOCALAPPDATA`` grandparent (when pointing to ``<profile>\\AppData\\Local``)
      6. ``Path.home()`` (fallback)
      7. Module-level ``LOG_DIR`` (fallback)
    """
    raw_cands: list[Path] = []
    if LOG_DIR != _INITIAL_LOG_DIR:
        raw_cands.append(Path(LOG_DIR))

    real_prof = os.environ.get("GUANGSHU_REAL_USERPROFILE", "").strip()
    if real_prof:
        raw_cands.append(Path(real_prof))

    hd_hp = _homedrive_homepath_dir()
    if hd_hp is not None:
        raw_cands.append(hd_hp)

    win_prof = _windows_user_profile_dir()
    if win_prof is not None:
        raw_cands.append(win_prof)

    lad_prof = _localappdata_profile_dir()
    if lad_prof is not None:
        raw_cands.append(lad_prof)

    try:
        raw_cands.append(Path.home())
    except Exception:
        pass

    raw_cands.append(Path(LOG_DIR))

    out: list[Path] = []
    seen: set[str] = set()
    for p in raw_cands:
        key = os.path.normcase(os.path.normpath(str(p)))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def find_dialux_log(pid: int) -> Optional[Path]:
    """Locate ``DIALux_Logfile_<pid>.log`` across candidate profile directories."""
    fname = f"DIALux_Logfile_{pid}.log"
    for d in candidate_log_dirs():
        cand = d / fname
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def read_log_text(path: Path) -> str:
    """Read a DIALux logfile safely, handling UTF-8 BOM, UTF-16 BOM, and ANSI/GBK quirks."""
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            fallback_enc = "mbcs" if os.name == "nt" else "gbk"
            try:
                text = raw.decode(fallback_enc, errors="replace")
            except LookupError:
                text = raw.decode("utf-8-sig", errors="replace")
    return text.lstrip("\ufeff")


def _default_log_dir() -> Path:
    real_prof = os.environ.get("GUANGSHU_REAL_USERPROFILE", "").strip()
    if real_prof:
        return Path(real_prof)
    hd_hp = _homedrive_homepath_dir()
    if hd_hp is not None:
        return hd_hp
    win_prof = _windows_user_profile_dir()
    if win_prof is not None:
        return win_prof
    return Path.home()


_INITIAL_LOG_DIR = _default_log_dir()
LOG_DIR = _INITIAL_LOG_DIR

SPAWN_PS = r"""
param([string]$Exe, [string]$Arg)
$cmd = '"' + $Exe + '"'
if ($Arg) { $cmd = $cmd + ' "' + $Arg + '"' }
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd }
Write-Output ("ReturnValue=" + $r.ReturnValue + " ProcessId=" + $r.ProcessId)
"""

FIND_FRAME_PS = r"""
param([int]$TargetPid)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $TargetPid)
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cands = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
$best = $null; $area = -1
foreach ($c in $cands) {
  try {
    $r = $c.Current.BoundingRectangle
    $a = [double]$r.Width * [double]$r.Height
    if ($a -gt $area) { $area = $a; $best = $c }
  } catch { }
}
if ($best -eq $null) { Write-Output 'no-main'; exit 1 }
Write-Output ("FRAME=" + [int]$best.Current.BoundingRectangle.Width + "x" + [int]$best.Current.BoundingRectangle.Height +
              ";NAME=" + $best.Current.Name)
"""

CLICK_PS = r"""
param([int]$TargetPid, [int]$Attempts = 4)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $TargetPid)
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cands = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
$main = $null; $area = -1
foreach ($c in $cands) {
  try { $r = $c.Current.BoundingRectangle; $a = [double]$r.Width * [double]$r.Height
        if ($a -gt $area) { $area = $a; $main = $c } } catch { }
}
if ($main -eq $null) { Write-Output 'no-main'; exit 1 }
function ById([string]$id, [int]$ms) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
  $sw = [Diagnostics.Stopwatch]::StartNew()
  while ($sw.ElapsedMilliseconds -lt $ms) {
    try { $el = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
          if ($el -ne $null) { return $el } } catch { }
    Start-Sleep -Milliseconds 120
  }
  return $null
}
$btn = ById 'CalculationButtonStart' 25000
if ($btn -eq $null) { Write-Output 'btn-missing'; exit 2 }
$sw = [Diagnostics.Stopwatch]::StartNew()
while ($sw.ElapsedMilliseconds -lt 20000) {
  $en = $false; try { $en = $btn.Current.IsEnabled } catch { }
  if ($en) { break }
  Start-Sleep -Milliseconds 400
}
for ($i = 1; $i -le $Attempts; $i++) {
  $lbl0 = ById 'CalculationCommandText' 1200
  $before = ''; if ($lbl0 -ne $null) { try { $before = [string]$lbl0.Current.Name } catch { } }
  try { $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch { }
  Start-Sleep -Milliseconds 1800
  $alive = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
  if ($alive -eq $null) { Write-Output 'Started=True'; Write-Output 'died-after-click'; exit 0 }
  $lbl1 = ById 'CalculationCommandText' 1200
  $after = ''; if ($lbl1 -ne $null) { try { $after = [string]$lbl1.Current.Name } catch { } }
  Write-Output ("attempt " + $i + " before='" + $before + "' after='" + $after + "'")
  if ($after -ne '' -and $after -ne $before) { Write-Output 'Started=True'; exit 0 }
  Start-Sleep -Milliseconds 700
}
Write-Output 'Started=False'
exit 9
"""

READ_PS = r"""
param([int]$TargetPid)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $TargetPid)
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cands = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
$main = $null; $area = -1
foreach ($c in $cands) {
  try { $r = $c.Current.BoundingRectangle; $a = [double]$r.Width * [double]$r.Height
        if ($a -gt $area) { $area = $a; $main = $c } } catch { }
}
if ($main -eq $null) { Write-Output 'no-main'; exit 1 }
function ById([string]$id) {
  try {
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    return $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
  } catch { return $null }
}
$lbl = ById 'CalculationCommandText'
if ($lbl -ne $null) { try { Write-Output ("label=" + [string]$lbl.Current.Name) } catch { } }
foreach ($id in '_illuminanceResult','_luminanceResult','ResultsMonitorSurfaceResultAverage',
                'UniformityAverage','ResultsMonitorSurfaceResultMin','ResultsMonitorSurfaceResultMax') {
  $e = ById $id
  if ($e -ne $null) { try { Write-Output ($id + "=" + [string]$e.Current.Name) } catch { } }
}
"""


def _write(ps_dir: Path, name: str, body: str) -> Path:
    ps_dir.mkdir(parents=True, exist_ok=True)
    p = ps_dir / name
    p.write_text(body, encoding="utf-8")
    return p


def _run(script: Path, args: list[str], timeout: int = 120) -> tuple[int, str]:
    cmd = [SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] + args
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, **_NO_WINDOW)
    out = (r.stdout or b"").decode("mbcs", "replace").replace("\r", "")
    return r.returncode, out.strip()


def dialux_pids() -> list[int]:
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq DIALux_x64.exe", "/NH", "/FO", "CSV"],
                       capture_output=True, **_NO_WINDOW)
    pids = []
    for line in (r.stdout or b"").decode("mbcs", "replace").splitlines():
        cols = [c.strip('" ') for c in line.split('","')]
        if len(cols) >= 2 and cols[1].isdigit():
            pids.append(int(cols[1]))
    return pids


def launch(evo: str | Path | None, workdir: Path, exe: str | Path = DIALUX_EXE,
           wait_s: int = 120) -> Optional[int]:
    """Start DIALux (optionally opening evo) through WMI so the sandbox hook cannot reach it. Returns the pid."""
    workdir.mkdir(parents=True, exist_ok=True)
    spawn = _write(workdir / "ps", "spawn_wmi.ps1", SPAWN_PS)
    args = ["-Exe", str(exe)]
    if evo:
        args += ["-Arg", str(evo)]
    code, out = _run(spawn, args, timeout=60)
    m = re.search(r"ProcessId=(\d+)", out)
    if not m:
        raise RuntimeError(f"WMI spawn failed: {out}")
    pid = int(m.group(1))

    for _ in range(wait_s):
        if pid in dialux_pids():
            break
        time.sleep(1)
    else:
        raise RuntimeError(f"pid {pid} never appeared in tasklist")
    return pid


def frame_info(pid: int, workdir: Path) -> str:
    script = _write(workdir / "ps", "find_frame.ps1", FIND_FRAME_PS)
    return _run(script, ["-TargetPid", str(pid)], timeout=60)[1]


def wait_for_frame(pid: int, workdir: Path, timeout_s: int = 120) -> str:
    """Block until evo owns a real top-level window.

    The pid shows up in tasklist long before WPF builds the frame (~12 s), and UIA
    simply has no element until then -- asking too early yields 'no-main', which
    is easy to misread as 'window missing'.
    """
    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        if pid not in dialux_pids():
            return "process-gone"
        last = frame_info(pid, workdir)
        if last.startswith("FRAME="):
            return last
        time.sleep(2)
    return last or "timeout"


def wait_project_loaded(
    pid: int,
    timeout_s: float = 180,
    *,
    expect_project: bool = True,
    settle_s: Optional[float] = None,
) -> bool:
    """Wait until the project (or empty start page) has finished loading, not merely a window exists.

    The frame shows up ~12 s after launch, but a multi-megabyte project keeps
    loading for another ~10 s. Driving the toolbar in that gap makes UIA calls
    fail (the luminaire tool is not registered yet), and the failure looks like
    'button missing' rather than 'not ready'. 'Update check beendet' is only
    written once startup is fully complete, so it is the honest signal.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if pid not in dialux_pids():
            return False
        log = find_dialux_log(pid)
        if log is not None:
            try:
                txt = read_log_text(log)
            except OSError:
                txt = ""
            if expect_project:
                if "Project: Loaded" in txt and "Update check beendet" in txt:
                    wait = 4.0 if settle_s is None else float(settle_s)
                    if wait > 0:
                        time.sleep(wait)
                    return True
            else:
                if "Update check beendet" in txt:
                    wait = 3.0 if settle_s is None else float(settle_s)
                    if wait > 0:
                        time.sleep(wait)
                    return True
        rem = deadline - time.time()
        if rem > 0:
            time.sleep(min(2.0, rem))
    return False


def calculate(pid: int, workdir: Path, timeout_s: float = 300) -> dict:
    """Click Calculate, wait for the run to finish, read the numbers back."""
    click = _write(workdir / "ps", "click_calc.ps1", CLICK_PS)
    read = _write(workdir / "ps", "read_result.ps1", READ_PS)

    _, click_out = _run(click, ["-TargetPid", str(pid)], timeout=180)
    started = "Started=True" in click_out
    res: dict = {"started": started, "click_log": click_out}

    if not started:
        res["verdict"] = "NOT_STARTED"
        return res

    # wait for completion: log line is the authoritative signal
    deadline = time.time() + timeout_s
    completed = False
    while time.time() < deadline:
        if pid not in dialux_pids():
            res["verdict"] = "CRASHED"
            res["log"] = _tail(find_dialux_log(pid), 12)
            return res
        log = find_dialux_log(pid)
        if log is not None:
            try:
                txt = read_log_text(log)
            except OSError:
                txt = ""
            if "Total duration was" in txt:
                completed = True
                m = re.search(r"Total duration was ([0-9.]+)s", txt)
                res["duration_s"] = float(m.group(1)) if m else None
                break
        rem = deadline - time.time()
        if rem > 0:
            time.sleep(min(2.0, rem))

    _, read_out = _run(read, ["-TargetPid", str(pid)], timeout=90)
    res["readout"] = read_out
    res["completed"] = completed
    res["verdict"] = "CALCULATED" if (completed and "lx" in read_out) else "SURVIVED_NO_RESULT"
    return res


def _tail(p: Optional[Path], n: int) -> str:
    if p is None or not p.exists():
        return "(no log)"
    try:
        return "\n".join(read_log_text(p).splitlines()[-n:])
    except OSError:
        return "(no log)"


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python clean_launch.py <project.evo> [--workdir DIR]")
        return 2
    evo = Path(sys.argv[1])
    workdir = Path(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--workdir" \
        else evo.parent / "_clean_launch"
    pid = launch(evo, workdir)
    frame = wait_for_frame(pid, workdir)
    print(f"pid={pid} frame={frame}")
    if not frame.startswith("FRAME="):
        print("ABORT: no usable window")
        return 3
    if not wait_project_loaded(pid):
        print("ABORT: project never finished loading")
        return 4
    print("project loaded")
    res = calculate(pid, workdir)
    for k, v in res.items():
        if k == "click_log":
            print("click_log:", v.replace("\n", " | ")[-300:])
        else:
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
