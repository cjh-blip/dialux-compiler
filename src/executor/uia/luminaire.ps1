## luminaire.ps1 -- product code: import a luminaire IES and place it in the
## open DIALux project via ArrangementFromSpace.
##
## This turns the hand-driven probes (import -> switch tool -> select prototype
## -> arrange -> save) into ONE callable product step so `demo_run.py --luminaires`
## can run the whole DWG->shell->lights pipeline automatically.
##
## Steps emitted (machine-readable, parsed by driver_plan.py):
##   STEP lum-import ok|fail <detail>
##   STEP lum-tool ok|fail <detail>
##   STEP lum-select ok|fail <detail>
##   STEP lum-arrange ok|fail <detail>
##   STEP lum-save ok|fail <detail>
##   STEP lum-done ok
##
## ASCII ONLY (PS 5.1 reads UTF-8 .ps1 as GBK; CJK breaks parsing).
param(
    # May be empty in replace mode: empty means the target product already
    # exists in this project's luminaire catalog, so no import happens.
    [string]$IesPath = '',
    [string]$PrototypeName = '',
    [string]$ProcessName = 'DIALux_x64',
    # 0 = pick by name (old behaviour); >0 = operate on exactly this process.
    # Needed because a WMI-launched evo exposes a 76x35 helper as "main window",
    # so name-based lookup plus MainWindowHandle points at the wrong element.
    [int]$TargetPid = 0,
    [int]$CountX = 0,
    [int]$CountY = 0,
    [ValidateSet('place','replace','import')][string]$Mode = 'place',
    [ValidateSet('all','selected')][string]$Scope = 'all',
    [string]$SourcePrototype = '',
    [int]$SourceCount = 0,
    [int]$SourceOrdinal = 0,
    [switch]$AssumeSelected,
    # Was 12000: too narrow for the list-select fallback when the dialog has to
    # repaint in the shared recent folder (E2 measured two early misses).
    [int]$TimeoutMs = 30000,
    [string]$StatePath = ''
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

if (-not ([System.Management.Automation.PSTypeName]'LU.U').Type) {
Add-Type @"
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;
namespace LU {
  public class U {
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern IntPtr FindWindowEx(IntPtr p, IntPtr c, string cls, string win);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, ref int pid);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetClassName(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, int m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, EntryPoint="SendMessageW")]
    public static extern IntPtr SendMessageW(IntPtr h, int m, IntPtr w, string l);
    // Timeout variants: a plain SendMessage blocks until the target thread pumps
    // the message. If the file dialog is busy (enumerating a folder, building
    // thumbnails) that never happens and the whole import hangs forever --
    // measured 2026-11-26: one run sat for 580 s until the outer timeout killed
    // it. SMTO_ABORTIFHUNG (0x0002) plus a few seconds is all we need.
    [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode, EntryPoint="SendMessageTimeoutW")]
    public static extern IntPtr SendMessageTimeoutStr(IntPtr h, int m, IntPtr w, string l, int flags, int ms, out IntPtr res);
    [DllImport("user32.dll", SetLastError=true, EntryPoint="SendMessageTimeoutW")]
    public static extern IntPtr SendMessageTimeout(IntPtr h, int m, IntPtr w, IntPtr l, int flags, int ms, out IntPtr res);
    // CDM_GETFOLDERPATH needs a writable buffer, not a string. Kept separate so
    // the existing string/IntPtr overloads stay untouched.
    [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode, EntryPoint="SendMessageTimeoutW")]
    public static extern IntPtr SendMessageTimeoutBuf(IntPtr h, int m, IntPtr w, StringBuilder l, int flags, int ms, out IntPtr res);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, int m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(int a, int b, bool f);
    [DllImport("kernel32.dll")] public static extern int GetCurrentThreadId();
    public static string Txt(IntPtr h) { StringBuilder b = new StringBuilder(1024); GetWindowText(h, b, 1024); return b.ToString(); }
    public static string Cls(IntPtr h) { StringBuilder b = new StringBuilder(256); GetClassName(h, b, 256); return b.ToString(); }
    public delegate bool EnumProc(IntPtr h, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr parent, EnumProc cb, IntPtr lParam);
    public static List<IntPtr> Tops() {
      List<IntPtr> r = new List<IntPtr>();
      EnumWindows(delegate(IntPtr h, IntPtr lp) { r.Add(h); return true; }, IntPtr.Zero);
      return r;
    }
    public static List<IntPtr> Children(IntPtr parent) {
      List<IntPtr> r = new List<IntPtr>();
      EnumChildWindows(parent, delegate(IntPtr h, IntPtr lp) { r.Add(h); return true; }, IntPtr.Zero);
      return r;
    }
  }
}
"@
}

function Emit([string]$name, [string]$status, [string]$detail = '') {
    # Straight to stdout, flushed per line. Two reasons:
    #  1) progress: the shell UI shows steps while they happen, not after;
    #  2) forensics: when a step hangs and the driver gets killed, a buffered
    #     pipe loses everything -- measured 2026-11-26, a 150 s hang produced
    #     zero STEP lines, so the blocking step could not be identified.
    [Console]::Out.WriteLine(("STEP {0} {1} {2}" -f $name, $status, $detail))
    [Console]::Out.Flush()
}

# Where-are-we mark: one line, overwritten in place, written BEFORE each risky
# UIA call. If a call never returns (measured 2026-12-08: the File menu path
# blocked past the 150 s watchdog with zero STEP output), the file still holds
# the label of the step that hung. Python reads it only after a timeout.
$script:MarkPath = $StatePath
$script:MarkT0 = [System.Diagnostics.Stopwatch]::StartNew()
function Mark([string]$label) {
    if ([string]::IsNullOrEmpty($script:MarkPath)) { return }
    try {
        $line = $label + ' ' + $script:MarkT0.ElapsedMilliseconds
        [System.IO.File]::WriteAllText(
            $script:MarkPath, $line, [System.Text.Encoding]::ASCII)
    } catch { }
}
Mark 'boot'

# First light: prove the driver started and which mode it is in. Without this a
# hang produces zero output and there is no way to tell "never started" from
# "started and blocked" (measured 2026-11-26: 150 s of silence).
Emit 'lum-start' 'ok' ('mode=' + $Mode + ' target=' + $TargetPid)

if ($TargetPid -gt 0) {
  $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
  # Stale target pid (a launch that restarted DIALux leaves the old pid behind):
  # fall back to name lookup instead of failing with no-dialux-process.
  if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
  $cands = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue)
  $proc = $cands | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($proc -eq $null -and $cands.Count -gt 0) {
    # MainWindowHandle = 0 does NOT mean "no window": .NET reports 0 whenever it
    # cannot resolve a main window (window owned by a child process, different
    # desktop, host started at another integrity level). Measured 2026-11-30:
    # inside the frozen host the process was clearly running, yet this gate said
    # no-dialux-process. Fall back to any process with the name and let the UIA
    # "largest top-level element" check below decide -- the WMI launch path
    # already relies on exactly that check.
    $proc = $cands | Select-Object -First 1
  }
}
if ($proc -eq $null) { Emit 'lum-import' 'fail' 'no-dialux-process'; exit 1 }
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
# Largest top-level element = the real frame. FindFirst would return whichever
# helper window the OS happens to list first (the WMI case).
$main = $null
$mainArea = 0
$kids = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
for ($ki = 0; $ki -lt $kids.Count; $ki++) {
  $ke = $kids.Item($ki)
  try {
    $kr = $ke.Current.BoundingRectangle
    $ka = [double]$kr.Width * [double]$kr.Height
    if ($ka -gt $mainArea) { $mainArea = $ka; $main = $ke }
  } catch { }
}
$hMain = [IntPtr]::Zero
if ($main -ne $null) { try { $hMain = [IntPtr]$main.Current.NativeWindowHandle } catch { } }
# What counts as "the main window" for popup filtering. Under WMI launch the OS
# reports a 76x35 helper as MainWindowHandle, and treating the real frame as a
# popup makes Close-Popups close DIALux itself. Prefer the measured frame.
$hFrame = $hMain
if ($hFrame -eq [IntPtr]::Zero) { $hFrame = [IntPtr]$proc.MainWindowHandle }
Emit 'lum-win' 'ok' ('pid=' + $proc.Id + ' frame=' + $hFrame)

# Bring DIALux to the foreground before driving it. Coordinate clicks land on
# whichever window is on top, and a stray foreground window eats every mouse
# event. AttachThreadInput is the standard workaround for SetForegroundWindow's
# "calling thread must own the foreground" rule.
$hFg = [LU.U]::GetForegroundWindow()
$tidFg = 0
if ($hFg -ne [IntPtr]::Zero) { [void][LU.U]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
$tidMe = [LU.U]::GetCurrentThreadId()
$attached = $false
if ($tidFg -ne 0 -and $tidFg -ne $tidMe) { $attached = [LU.U]::AttachThreadInput($tidMe, $tidFg, $true) }
$fgSet = $false
if ($hFrame -ne [IntPtr]::Zero) { $fgSet = [LU.U]::SetForegroundWindow($hFrame) }
if ($attached) { [void][LU.U]::AttachThreadInput($tidMe, $tidFg, $false) }
Start-Sleep -Milliseconds 500
# SetForegroundWindow returns false when the OS refuses (another window owns the
# foreground and the calling thread is not allowed to steal it). Reporting the
# boolean makes bring-to-front verifiable instead of silent: if the user's
# desktop helper fights it, `set=False` shows up in the STEP stream.
Emit 'lum-foreground' 'ok' ('set=' + $fgSet)

$COND = [System.Windows.Automation.Condition]::TrueCondition

function ById([string]$id, [int]$ms = 5000) {
  $c = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
  $sw = [Diagnostics.Stopwatch]::StartNew()
  while ($sw.ElapsedMilliseconds -lt $ms) {
    $e = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
    if ($e -ne $null) { return $e }
    Start-Sleep -Milliseconds 120
  }
  return $null
}
function Close-Popups {
  foreach ($h in [LU.U]::Tops()) {
    if (-not [LU.U]::IsWindowVisible($h)) { continue }
    $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
    if ($dpid -ne $proc.Id -or $h -eq $hFrame) { continue }
    $cls = [LU.U]::Cls($h)
    if ($cls -eq '#32770') {
      $c2 = [LU.U]::GetDlgItem($h, 2)
      if ($c2 -ne [IntPtr]::Zero) { $r1 = [IntPtr]::Zero
        [void][LU.U]::SendMessageTimeout($c2, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 3000, [ref]$r1) }
    } else {
      $closed = $false
      try {
        $w = [System.Windows.Automation.AutomationElement]::FromHandle($h)
        $cb = ById 'ButtonClose'
        if ($cb -ne $null) { $cb.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $closed = $true }
        if (-not $closed) {
          # 2026-12-11: WPF notices (e.g. "recalculate now?") carry no ButtonClose
          # and ignore WM_CLOSE. Click a No/Cancel/Close button by name. The
          # regex uses \u escapes so this file stays pure ASCII.
          $bc = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Button)
          $btns = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $bc)
          for ($i = 0; $i -lt $btns.Count; $i++) {
            $bn = ''
            try { $bn = [string]$btns.Item($i).Current.Name } catch { }
            if ($bn -match '^\s*(\u5426|\u53D6\u6D88|\u5173\u95ED|No|Cancel|Close)\s*$') {
              try { $btns.Item($i).GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $closed = $true; break } catch { }
            }
          }
        }
      } catch { }
      if (-not $closed) { [void][LU.U]::PostMessage($h, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) }
    }
  }
  Start-Sleep -Milliseconds 1000
}
function Cancel-FileDialogs {
  foreach ($h in [LU.U]::Tops()) {
    if (-not [LU.U]::IsWindowVisible($h)) { continue }
    $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
    if ($dpid -ne $proc.Id) { continue }
    if ([LU.U]::Cls($h) -eq '#32770' -and [LU.U]::GetDlgItem($h, 2) -ne [IntPtr]::Zero -and [LU.U]::GetDlgItem($h, 1148) -ne [IntPtr]::Zero) {
      $r2 = [IntPtr]::Zero
      [void][LU.U]::SendMessageTimeout([LU.U]::GetDlgItem($h, 2), 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 3000, [ref]$r2)
    }
  }
  Start-Sleep -Milliseconds 600
}
function Find-FileDialog([int]$ownerPid, [int]$ms = 10000) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  while ($sw.ElapsedMilliseconds -lt $ms) {
    $prev = [IntPtr]::Zero
    while ($true) {
      $h = [LU.U]::FindWindowEx([IntPtr]::Zero, $prev, '#32770', [NullString]::Value)
      if ($h -eq [IntPtr]::Zero) { break }
      $prev = $h
      $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
      if ($dpid -eq $ownerPid -and [LU.U]::IsWindowVisible($h)) {
        if ([LU.U]::GetDlgItem($h, 1) -ne [IntPtr]::Zero -and [LU.U]::GetDlgItem($h, 1148) -ne [IntPtr]::Zero) { return $h }
      }
    }
    Start-Sleep -Milliseconds 200
  }
  return [IntPtr]::Zero
}

# ---- file-dialog folder helpers (2026-11-30)
# Why: a brand-new IES is not in the folder the dialog happens to show, and
# WM_SETTEXT does not update the shell's internal filename state. The reliable
# route is to put the file where the dialog is looking, reopen it, and pick the
# row by name. No text readback is used as a success signal.
function Get-DialogFolder([IntPtr]$hDlg) {
  if ($hDlg -eq [IntPtr]::Zero) { return '' }
  # 1) classic common-dialog message. Some Vista+ dialogs still answer it.
  try {
    $sb = New-Object System.Text.StringBuilder 1024
    $r = [IntPtr]::Zero
    [void][LU.U]::SendMessageTimeoutBuf($hDlg, 0x0466, [IntPtr]1024, $sb, 0x0002, 3000, [ref]$r)
    $p = $sb.ToString().Trim()
    if ($p.Length -gt 0 -and (Test-Path -LiteralPath $p -PathType Container)) { return $p }
  } catch { }
  # 2) address bar. The dialog has several ToolbarWindow32 children (navigation,
  # upper segment, address); GetDlgItem(1001) often returns 0 because the
  # address toolbar is not a direct child. Scan them all and keep the one whose
  # window text carries a path: "Address: D:\tmp\...\ies".
  $cands = @()
  $hTB = [LU.U]::GetDlgItem($hDlg, 1001)
  if ($hTB -ne [IntPtr]::Zero) { $cands += $hTB }
  foreach ($h in [LU.U]::Children($hDlg)) {
    if ([LU.U]::Cls($h) -eq 'ToolbarWindow32') { $cands += $h }
  }
  foreach ($h in $cands) {
    try {
      $t = [LU.U]::Txt($h).Trim()
      if ($t.Length -eq 0) { continue }
      $m = [regex]::Match($t, '([A-Za-z]:\\.*)$')
      if (-not $m.Success) { $m = [regex]::Match($t, '(\\\\[^\s].*)$') }
      if ($m.Success) {
        $p = $m.Groups[1].Value.Trim()
        if (Test-Path -LiteralPath $p -PathType Container) { return $p }
      }
    } catch { }
  }
  return ''
}

function Copy-IesIntoFolder([string]$src, [string]$folder, [string]$name) {
  try {
    $dest = Join-Path $folder $name
    if (Test-Path -LiteralPath $dest) {
      $a = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash
      $b = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
      if ($a -eq $b) { return $name }
      $base = [IO.Path]::GetFileNameWithoutExtension($name)
      $ext = [IO.Path]::GetExtension($name)
      for ($i = 1; $i -le 20; $i++) {
        $cand = $base + '__probe' + $i + $ext
        $p = Join-Path $folder $cand
        if (-not (Test-Path -LiteralPath $p)) {
          Copy-Item -LiteralPath $src -Destination $p -ErrorAction Stop
          return $cand
        }
      }
      return ''
    }
    Copy-Item -LiteralPath $src -Destination $dest -ErrorAction Stop
    return $name
  } catch { return '' }
}

function Select-DialogRow([IntPtr]$hDlg, [string]$name) {
  $script:SelRowNames = @()
  if ($hDlg -eq [IntPtr]::Zero -or -not [LU.U]::IsWindowVisible($hDlg)) { return $false }
  try {
    $dlg = [System.Windows.Automation.AutomationElement]::FromHandle($hDlg)
    # Candidates: full name, extension-stripped, vendor-prefix-stripped. The
    # dialog may show any spelling, and evo strips vendor prefixes (opple_...)
    # in its catalog, so an exact-name-only match is too brittle (measured
    # 2026-12-09: row-missing-after-copy on a freshly imported project).
    $cands = @($name)
    $noext = [IO.Path]::GetFileNameWithoutExtension($name)
    if ($noext.Length -gt 0 -and $cands -notcontains $noext) { $cands += $noext }
    if ($name -match '^[^_]+_(.+)$') {
      $stripped = $Matches[1]
      if ($cands -notcontains $stripped) { $cands += $stripped }
      $strippedNoext = [IO.Path]::GetFileNameWithoutExtension($stripped)
      if ($cands -notcontains $strippedNoext) { $cands += $strippedNoext }
    }
    $lc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $it = $null
    for ($try = 0; $try -lt 5 -and $it -eq $null; $try++) {
      $items = $dlg.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lc)
      $names = @()
      for ($i = 0; $i -lt $items.Count; $i++) {
        $nm = ''
        try { $nm = [string]$items.Item($i).Current.Name } catch { }
        if ($nm.Length -gt 0) { $names += $nm }
      }
      $script:SelRowNames = $names
      for ($ci = 0; $ci -lt $cands.Count -and $it -eq $null; $ci++) {
        for ($i = 0; $i -lt $names.Count; $i++) {
          if ($names[$i].IndexOf($cands[$ci], [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $it = $items.Item($i); break
          }
        }
      }
      if ($it -eq $null) { Start-Sleep -Milliseconds 800 }
    }
    if ($it -eq $null) { return $false }
    $it.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    Start-Sleep -Milliseconds 300
    $it.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    return $true
  } catch { return $false }
}

function Open-ImportDialog {
  Close-Popups
  Cancel-FileDialogs
  Emit 'lum-clean' 'ok' 'popups cleared'
  Mark 'import.file-find'
  $f = ById 'File'
  if ($f -eq $null) { Emit 'lum-import' 'fail' 'file-menu-missing'; return [IntPtr]::Zero }
  Mark 'import.file-collapse'
  try { $f.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
  Start-Sleep -Milliseconds 200
  Mark 'import.file-expand'
  Emit 'lum-menu' 'ok' 'file-expand'
  try { $f.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand() } catch {
    Emit 'lum-import' 'fail' 'file-menu-expand-failed'; return [IntPtr]::Zero
  }
  Start-Sleep -Milliseconds 400
  Mark 'import.import-find'
  $imp = ById 'Import' 6000
  if ($imp -eq $null) { Emit 'lum-import' 'fail' 'import-menu-missing'; return [IntPtr]::Zero }
  Mark 'import.import-expand'
  Emit 'lum-menu' 'ok' 'import-expand'
  try { $imp.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand() } catch { }
  Start-Sleep -Milliseconds 400
  Mark 'import.item-find'
  $il = ById 'ImportLuminaire' 4000
  if ($il -eq $null) { Emit 'lum-import' 'fail' 'import-luminaire-missing'; return [IntPtr]::Zero }
  Mark 'import.item-invoke'
  Emit 'lum-menu' 'ok' 'item-invoke'
  try { $il.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch {
    Emit 'lum-import' 'fail' 'import-luminaire-invoke-failed'; return [IntPtr]::Zero
  }
  Mark 'import.dialog-wait'
  $h = Find-FileDialog $proc.Id 15000
  Emit 'lum-dlg' 'ok' ('hwnd=' + $h)
  return $h
}

function Invoke-PathRoute([IntPtr]$hDlg, [string]$full) {
  # Last resort only. WM_SETTEXT renders the path but the shell may keep its own
  # empty filename state, so this route is judged by the wizard that follows,
  # never by a text readback.
  if ($hDlg -eq [IntPtr]::Zero) { return $false }
  $hCombo = [LU.U]::GetDlgItem($hDlg, 1148)
  $hEdit = [IntPtr]::Zero
  if ($hCombo -ne [IntPtr]::Zero) {
    $hInner = [LU.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'ComboBox', [NullString]::Value)
    if ($hInner -ne [IntPtr]::Zero) {
      $hEdit = [LU.U]::FindWindowEx($hInner, [IntPtr]::Zero, 'Edit', [NullString]::Value)
    }
    if ($hEdit -eq [IntPtr]::Zero) {
      $hEdit = [LU.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'Edit', [NullString]::Value)
    }
  }
  if ($hEdit -eq [IntPtr]::Zero) { return $false }
  try {
    $res = [IntPtr]::Zero
    [void][LU.U]::SendMessageTimeoutStr($hEdit, 0x000C, [IntPtr]::Zero, $full, 0x0002, 3000, [ref]$res)
    Start-Sleep -Milliseconds 600
  } catch { return $false }
  Emit 'lum-typed' 'ok' 'typed=true'
  $hOpen = [LU.U]::GetDlgItem($hDlg, 1)
  if ($hOpen -eq [IntPtr]::Zero) { return $false }
  [void][LU.U]::PostMessage($hOpen, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
  Start-Sleep -Milliseconds 1500
  if ([LU.U]::IsWindowVisible($hDlg)) {
    $r3 = [IntPtr]::Zero
    [void][LU.U]::SendMessageTimeout($hOpen, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 12000, [ref]$r3)
  }
  Emit 'lum-open' 'ok' 'open clicked'
  return $true
}

# ---- readback helpers for the filename field (added 2026-10-20, review round)
# A read only counts when the returned text CARRIES $full: a stale non-empty
# read must not be mistaken for a landing, and a path found twice is the
# double-paste symptom (the caller then refuses the paste route).
function Count-LumPath([string]$t, [string]$p) {
  if ([string]::IsNullOrEmpty($t)) { return 0 }
  $n = 0
  $i = 0
  while ($true) {
    $i = $t.IndexOf($p, $i, [System.StringComparison]::OrdinalIgnoreCase)
    if ($i -lt 0) { break }
    $n++
    $i += $p.Length
  }
  return $n
}

# Second gate: the dialog's UIA Name tree. Win32 GetWindowText on an edit that
# lives in ANOTHER process can come back empty while the text renders
# (measured in dialux_driver.ps1, 2026-10-20); this dialog's Name tree does
# show the field text. Returns '' when nothing carries the needle.
function Read-LumFieldUiA($hDlg, [string]$needle) {
  try {
    $dlg = [System.Windows.Automation.AutomationElement]::FromHandle($hDlg)
    $all = $dlg.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                         [System.Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $all.Count; $i++) {
      $nm = ''
      try { $nm = [string]$all.Item($i).Current.Name } catch { }
      if ($nm.Length -gt 0 -and
          $nm.IndexOf($needle, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $nm }
    }
  } catch { }
  return ''
}

# 2026-11-25: IesPath is only needed when the NEW product must be imported first.
# Replace also covers a common case: the target product already exists in this
# project's luminaire catalog (two products swapped in one project, or imported
# earlier). Then the file dialog is unnecessary, which also bypasses the
# "non-member manufacturer" paywall. So IesPath may be empty in replace mode.
$target = ''
$skipImport = [string]::IsNullOrWhiteSpace($IesPath)
if ($skipImport -and $Mode -ne 'replace') { Emit 'lum-import' 'fail' 'ies-missing'; exit 1 }
if (-not $skipImport) {
if (-not (Test-Path -LiteralPath $IesPath)) { Emit 'lum-import' 'fail' 'ies-missing'; exit 1 }
$target = Split-Path -Leaf $IesPath

# ---------------------------------------------------------------- 1) import IES
$full = (Resolve-Path -LiteralPath $IesPath).Path
$hDlg = Open-ImportDialog
if ($hDlg -eq [IntPtr]::Zero) { Emit 'lum-import' 'fail' 'file-dialog-not-found'; exit 1 }
Start-Sleep -Milliseconds 2500

# --- choose the file by putting it where the dialog is looking -------------
# Measured 2026-11-26: WM_SETTEXT renders the path but the shell's internal
# filename state can stay empty; clicking Open then does nothing. So the primary
# route is: read the dialog's current folder, copy the IES in, reopen, pick the
# row by name. Text write is only the last resort.
$invoked = $false
$route = ''

if (Select-DialogRow $hDlg $target) {
  $invoked = $true
  $route = 'direct'
  Emit 'lum-pick' 'ok' ('row=' + $target)
}

if (-not $invoked -and $hDlg -ne [IntPtr]::Zero -and [LU.U]::IsWindowVisible($hDlg)) {
  if (Invoke-PathRoute $hDlg $full) {
    $invoked = $true
    $route = 'path'
  }
}

# 2026-12-10: folder-copy fallback only after path route failed. The probe
# can land in a stale directory and report unrelated rows.
if (-not $invoked) {
  $folder = Get-DialogFolder $hDlg
  if ($folder.Length -gt 0) {
    Emit 'lum-folder' 'ok' $folder
    $copyName = Copy-IesIntoFolder $full $folder $target
    if ($copyName.Length -gt 0) {
      Emit 'lum-copy' 'ok' ('name=' + $copyName)
      $target = $copyName
      Cancel-FileDialogs
      $hDlg = Open-ImportDialog
      if ($hDlg -ne [IntPtr]::Zero) {
        Start-Sleep -Milliseconds 2500
        # The re-opened dialog may show a different folder than the one we
        # copied into (measured 2026-12-09: row-missing-after-copy). Re-read
        # the folder and, if it moved, copy the IES there too and reopen once.
        $folder2 = Get-DialogFolder $hDlg
        if ($folder2.Length -gt 0 -and $folder2 -ne $folder) {
          $copyName2 = Copy-IesIntoFolder $full $folder2 $target
          if ($copyName2.Length -gt 0) {
            $target = $copyName2
            Cancel-FileDialogs
            $hDlg = Open-ImportDialog
            if ($hDlg -ne [IntPtr]::Zero) { Start-Sleep -Milliseconds 2500 }
          }
        }
        if (Select-DialogRow $hDlg $target) {
          $invoked = $true
          $route = 'folder'
          Emit 'lum-pick' 'ok' ('row=' + $target)
        } else {
          Emit 'lum-pick' 'fail' ('row-missing-after-copy have=' + ($script:SelRowNames -join ' | '))
        }
      }
    } else {
      Emit 'lum-copy' 'fail' 'copy-failed'
    }
  } else {
    Emit 'lum-folder' 'fail' 'folder-unreadable'
  }
}

Emit 'lum-wait' 'ok' ('route=' + $route)
# Two spaced checks instead of a tight loop: evo parses the photometry here and
# a UIA call made while its UI thread is busy can block for minutes.
Start-Sleep -Milliseconds 6000
if ((ById 'FinishPage' 2000) -eq $null) {
  Start-Sleep -Milliseconds 5000
  [void](ById 'FinishPage' 2000)
}

# Last row attempt if no wizard appeared and a dialog is still up.
if ((ById 'FinishPage' 400) -eq $null -and $hDlg -ne [IntPtr]::Zero -and [LU.U]::IsWindowVisible($hDlg)) {
  if (Select-DialogRow $hDlg $target) {
    $invoked = $true
    $route = 'late-pick'
    [void](ById 'FinishPage' 4000)
  }
}
$wizNow = (ById 'FinishPage' 400)
if ($wizNow -eq $null -and $hDlg -ne [IntPtr]::Zero -and [LU.U]::IsWindowVisible($hDlg)) {
  Cancel-FileDialogs
  Emit 'lum-import' 'fail' ('target-not-in-dialog:' + $target)
  exit 1
}
if (-not $invoked -and $wizNow -eq $null) {
  Cancel-FileDialogs
  Emit 'lum-import' 'fail' ('target-not-in-dialog:' + $target)
  exit 1
}

# BM_CLICK performs the load but never destroys the window (measured): close a
# leftover file dialog so it cannot collapse the main window's UIA tree later.
if ([LU.U]::IsWindowVisible($hDlg)) { Cancel-FileDialogs }
# paywall check
$paywall = $false
foreach ($h in [LU.U]::Tops()) {
  if (-not [LU.U]::IsWindowVisible($h)) { continue }
  $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
  if ($dpid -ne $proc.Id -or $h -eq $hFrame) { continue }
  try {
    $w = [System.Windows.Automation.AutomationElement]::FromHandle($h)
    $c = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'ButtonBuyNow')
    if ($w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c) -ne $null) { $paywall = $true }
  } catch { }
}
if ($paywall) { Close-Popups; Emit 'lum-import' 'fail' 'paywall'; exit 1 }
Emit 'lum-import' 'ok'

# ---------------------------------------------------------------- 1a) finish wizard
# 2026-11-26 measured (cjh spotted the still-open dialog): after Open, evo does
# NOT import anything yet. It opens an in-window wizard, reachable in the main
# window's UIA tree under the LuminaireArrangementTool tab, with:
#   PreviousPage (disabled) / CancelPage / FinishPage
#   PART_Input x5 (housing L/W/H and photometry L/W/H, metres)
#   a "round housing" checkbox
# Nothing reaches the catalog until FinishPage is invoked. The old code stopped
# after the file dialog, so the wizard sat there waiting for a human while the
# step reported ok -- and a later Save wrote an unchanged project (prototype
# count 4->4, byte size identical). That was the real cause of the "new IES
# never shows up" symptom, not a broken import channel.
$fin = ById 'FinishPage' 20000
if ($fin -eq $null) {
  # No wizard at all: evo deduplicates imported products, so a product that is
  # already in the catalog goes straight in without asking for its size. This is
  # the normal path on the second run of the same IES, NOT a failure -- measured
  # 2026-11-26: import "wizard-not-found" was followed by a successful placement
  # named "NVC PROBE_IMPORT_002.IES". Whether the product is really usable is
  # decided downstream, by selecting it in the catalog when placing.
  Emit 'lum-import-finish' 'ok' 'wizard=none(already-in-catalog)'
  $closed = $true
  $wizMsg = ''
} else {
if (-not $fin.Current.IsEnabled) {
  Emit 'lum-import-finish' 'fail' 'finish-disabled'
  exit 1
}
try {
  $fin.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
} catch {
  Emit 'lum-import-finish' 'fail' ('invoke-error:' + $_.Exception.Message)
  exit 1
}
# The panel is gone when FinishPage disappears from the tree or goes offscreen.
# Poll instead of a fixed sleep: the wizard does a real parse of the photometry
# file, and its duration depends on the file size.
$swF = [Diagnostics.Stopwatch]::StartNew()
$closed = $false
while ($swF.ElapsedMilliseconds -lt 30000) {
  $still = ById 'FinishPage' 250
  if ($still -eq $null) { $closed = $true; break }
  try { if ($still.Current.IsOffscreen) { $closed = $true; break } } catch { $closed = $true; break }
  Start-Sleep -Milliseconds 300
}
Start-Sleep -Milliseconds 700

# An import that evo rejects raises a modal message box. Report its text instead
# of swallowing it: "wizard closed" alone does not mean "product usable".
$wizMsg = ''
foreach ($h in [LU.U]::Tops()) {
  if (-not [LU.U]::IsWindowVisible($h)) { continue }
  $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
  if ($dpid -ne $proc.Id -or $h -eq $hFrame) { continue }
  if ([LU.U]::Cls($h) -ne '#32770') { continue }
  $wizMsg = [LU.U]::Txt($h)
  if ([string]::IsNullOrWhiteSpace($wizMsg)) {
    try {
      $w0 = [System.Windows.Automation.AutomationElement]::FromHandle($h)
      $tc = New-Object System.Windows.Automation.PropertyCondition(
          [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
          [System.Windows.Automation.ControlType]::Text)
      $te = $w0.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tc)
      $parts = @()
      for ($i = 0; $i -lt $te.Count; $i++) {
        try { if ($te.Item($i).Current.Name) { $parts += $te.Item($i).Current.Name } } catch { }
      }
      $wizMsg = ($parts -join ' / ')
    } catch { }
  }
  if (-not [string]::IsNullOrWhiteSpace($wizMsg)) { break }
}
if ([string]::IsNullOrWhiteSpace($wizMsg)) {
  Emit 'lum-import-finish' 'ok' ('wizard=' + $(if ($closed) { 'closed' } else { 'still-open' }))
} else {
  Emit 'lum-import-finish' 'ok' ('wizard=' + $(if ($closed) { 'closed' } else { 'still-open' }) + ' dialog=' + $wizMsg)
}
}   # end of: wizard present or not
}   # end of: the "import a new IES first" branch

# ---------------------------------------------------------------- 1b) import only
# Mode=import stops here. Needed by the "place at drawing coordinates" chain:
# placing by coordinate selects an EXISTING catalog prototype, so the product has
# to be imported into the project first. Before this mode existed the only ways in
# were place (import + auto grid, which destroys the coordinates) and replace
# (import + swap prototypes of existing luminaires) -- neither is usable.
# No save: the catalog entry lives in memory, and the placement action saves later.
if ($Mode -eq 'import') {
  Close-Popups
  # 2026-11-26 measured: evo does NOT report whether the file was accepted. After
  # importing a brand-new IES with different photometry and pressing Save, the
  # project still had the same prototype count and the file was unchanged -- i.e.
  # the dialog flow completed and nothing was added. Emitting "ok" here would be a
  # false positive, and this same import block is shared with place/replace.
  # So the step name says what is actually known: the import was requested.
  # Callers must verify by using the product (selecting it in the catalog), and
  # that verification is exactly what place_luminaire_at does before placing.
  Emit 'lum-import-requested' 'ok' ('ies=' + $target + ' wizard=' + $(if ($closed) { 'closed' } else { 'still-open' }) + ' verified=no')
  exit 0
}

# ---------------------------------------------------------------- 2) switch tool
Close-Popups
$probe = ById 'aid_ArrangementFromSpace' 1500
if ($probe -eq $null) {
  $menu = ById 'MenuGotoConstructionMode' 6000
  if ($menu -eq $null) { Emit 'lum-tool' 'fail' 'construction-menu-missing'; exit 1 }
  try { $menu.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
  Start-Sleep -Milliseconds 300
  $menu.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 1200
  $item = ById 'MenuGotoShowLuminaireArrangementTool' 6000
  if ($item -eq $null) { Emit 'lum-tool' 'fail' 'arrangement-tool-missing'; exit 1 }
  $item.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  Start-Sleep -Milliseconds 3000
}
if ((ById 'aid_ArrangementFromSpace' 2000) -eq $null) { Emit 'lum-tool' 'fail' 'tool-not-active'; exit 1 }
Emit 'lum-tool' 'ok'

# 2026-12-10: user found On/Off point-select must be active before the
# change-prototype buttons are enabled. Try known ids and visible names;
# a missing control is a warning, never a silent success.
if ($Mode -eq 'replace') {
  $pick = $null
  $pickIds = @('aid_StartPointSelection','aid_LuminairePointSelection',
               'aid_ToggleLuminaireSelection','aid_SelectLuminaire')
  foreach ($id in $pickIds) {
    $pick = ById $id 300
    if ($pick -ne $null) { break }
  }
  if ($pick -eq $null) {
    $mainAll = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)
    for ($i = 0; $i -lt $mainAll.Count; $i++) {
      try {
        $nmPick = [string]$mainAll.Item($i).Current.Name
        if ($nmPick -match '(?i)(point.?select|select.?point|luminaire.?select|select.?luminaire|point.?placement|lamp.?position)') {
          $pick = $mainAll.Item($i); break
        }
      } catch { }
    }
  }
  if ($pick -ne $null) {
    try {
      $ip = $pick.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
      $ip.Invoke()
      Emit 'rep-pick' 'ok' ('name=' + [string]$pick.Current.Name)
    } catch {
      try {
        $tp = $pick.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        if ($tp.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) {
          $tp.Toggle()
        }
        Emit 'rep-pick' 'ok' ('toggle=' + [string]$pick.Current.Name)
      } catch { Emit 'rep-pick' 'ok' 'skip=found-but-not-invokable' }
    }
    Start-Sleep -Milliseconds 1200
  } else {
    Emit 'rep-pick' 'ok' 'skip=point-select-control-not-found'
  }
}

# ---------------------------------------------------------------- 2b) replace prototype
# 2026-11-25: DIALux's "replace" entry is a real UIA button, not a menu-only
# feature. Probe on a copy of 208_rebuilt_trial.evo found:
#   aid_StartChangePrototypeSelected / aid_StartChangePrototypeAll (InvokePattern)
#   -> ToolPartChangePrototypes + ExecutePrototypeChange (InvokePattern)
# Replace mode keeps geometry: it only swaps the product prototype; coordinates
# and placement objects stay put.  The source type must be selected in the
# catalog before starting, otherwise DIALux has no type to replace.
if ($Mode -eq 'replace') {
  if ($Scope -eq 'all' -and [string]::IsNullOrWhiteSpace($SourcePrototype)) {
    Emit 'rep-source' 'fail' 'source-prototype-missing'; exit 1
  }

  $cat = ById 'LuminaireCatalogButton' 3000
  if ($cat -eq $null) { Emit 'rep-source' 'fail' 'catalog-btn-missing'; exit 1 }
  # Outcome-driven open (2026-12-11 real run): after the IES import wizard the
  # catalog popup can be shut while ToggleState still reads On, so the old
  # "toggle only when Off" left it closed and the next step died with
  # catalog-listbox-missing. Watch the LISTBOX itself and toggle until it shows.
  $lb = ById 'CatalogListBox' 1200
  for ($try = 0; $try -lt 3 -and $lb -eq $null; $try++) {
    try {
      $tg = $cat.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
      $tg.Toggle()
    } catch { }
    Start-Sleep -Milliseconds 1800
    $lb = ById 'CatalogListBox' 4000
  }
  if ($lb -eq $null) {
    $treeN = 0
    try { $treeN = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND).Count } catch { }
    $wins = @()
    foreach ($h in [LU.U]::Tops()) {
      if (-not [LU.U]::IsWindowVisible($h)) { continue }
      $dpid = 0; [void][LU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
      if ($dpid -ne $proc.Id -or $h -eq $hFrame) { continue }
      $wins += ([LU.U]::Cls($h) + '|' + [LU.U]::Txt($h))
    }
    Emit 'rep-source' 'fail' ('catalog-listbox-missing tree=' + $treeN + ' windows=' + ($wins -join ';'))
    exit 1
  }
  $items = $lb.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)

  function Find-Prototype([string]$needle) {
    if ([string]::IsNullOrWhiteSpace($needle)) { return $null }
    $lbNow = ById 'CatalogListBox' 3000
    if ($lbNow -eq $null) { return $null }
    $itemsNow = $lbNow.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)
    $cands = @($needle)
    if ($needle -match '^[^_]+_(.+)$') { $cands += $Matches[1] }
    foreach ($cand in $cands) {
      for ($i = 0; $i -lt $itemsNow.Count; $i++) {
        $nm = ''
        try { $nm = [string]$itemsNow.Item($i).Current.Name } catch { }
        if ($nm -match [regex]::Escape($cand)) { return $itemsNow.Item($i) }
      }
    }
    # Fallback (2026-12-11 real run): DIALux renames STF placeholders to a
    # localized label whose AutomationId carries a non-ASCII prefix
    # ("please replace"), while product rows have an ASCII AutomationId. The
    # placeholder ListItem exposes its ordinal in an inner '_textBlockName'
    # child text (e.g. "placeholder 1 - please replace"). Match by ordinal:
    # 1 = first STF model, 2 = second, and so on. The per-element count text
    # is not reliable (it disappears depending on the catalog view).
    if ($SourceOrdinal -gt 0) {
      $lc = New-Object System.Windows.Automation.PropertyCondition(
          [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
          [System.Windows.Automation.ControlType]::ListItem)
      $rows = $lbNow.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lc)
      for ($i = 0; $i -lt $rows.Count; $i++) {
        $row = $rows.Item($i)
        $rid = ''
        try { $rid = [string]$row.Current.AutomationId } catch { }
        if ($rid -notmatch '[^\x00-\x7F]') { continue }
        $nbc = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
            '_textBlockName')
        $nb = $row.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $nbc)
        $nbt = ''
        try { $nbt = [string]$nb.Current.Name } catch { }
        $m = [regex]::Match($nbt, '(\d+)')
        if ($m.Success -and [int]$m.Groups[1].Value -eq $SourceOrdinal) { return $row }
      }
    }
    return $null
  }

  if ($Scope -eq 'all') {
    # -AssumeSelected: the operator already picked the source prototype in
    # DIALux. We do not guess or fake a selection; we only verify the button.
    if (-not $AssumeSelected) {
      $src = Find-Prototype $SourcePrototype
      if ($src -eq $null) {
        # 2026-12-11: placeholder rows are NAMED "please replace" (a direct
        # ListItem Name, available immediately). Match by that NAME, not the
        # lazy _textBlockName child (which can be empty right after the catalog
        # re-renders) and not "any non-ASCII" (which also hits Chinese product
        # names). \u8BF7\u66FF\u6362 = the three chars of "please replace".
        $lb2 = ById 'CatalogListBox' 2000
        $ph = @()
        if ($lb2 -ne $null) {
          $lcc = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ListItem)
          $rr = $lb2.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lcc)
          for ($j = 0; $j -lt $rr.Count; $j++) {
            $nmj = ''
            try { $nmj = [string]$rr.Item($j).Current.Name } catch { }
            if ($nmj -match '\u8BF7\u66FF\u6362') { $ph += $rr.Item($j) }
          }
        }
        if ($ph.Count -eq 1) { $src = $ph[0] }
      }
      if ($src -eq $null) {
        # Diagnostic dump: every ListItem row + its _textBlockName text, so the
        # next failure report tells us exactly what the catalog looked like.
        $diag = @()
        $lb3 = ById 'CatalogListBox' 2000
        if ($lb3 -ne $null) {
          $lcd = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ListItem)
          $rd = $lb3.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lcd)
          for ($k = 0; $k -lt $rd.Count; $k++) {
            $ridk = ''; $tbk = ''
            try { $ridk = [string]$rd.Item($k).Current.AutomationId } catch { }
            try {
              $nbk = $rd.Item($k).FindFirst([System.Windows.Automation.TreeScope]::Descendants,
                  (New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
                    '_textBlockName')))
              $tbk = [string]$nbk.Current.Name
            } catch { }
            $diag += ('id=' + $ridk + '|tb=' + $tbk)
          }
        }
        Emit 'rep-source' 'fail' ('source-prototype-not-found needle=' + $SourcePrototype + ' ord=' + $SourceOrdinal + ' items=' + ($diag -join ';'))
        exit 1
      }
      try { $src.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() } catch { Emit 'rep-source' 'fail' 'source-select-failed'; exit 1 }
      Start-Sleep -Milliseconds 1500
    }
    # Diagnostics: after importing the target IES it often becomes the
    # catalog current item, which disables StartChangePrototypeAll.
    # Emit current items / selected item / button state in rep-source failure.
    $namesNow = @()
    $selectedNow = @()
    $lbDiag = ById 'CatalogListBox' 3000
    if ($lbDiag -ne $null) {
      $itemsDiag = $lbDiag.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)
      for ($i = 0; $i -lt $itemsDiag.Count; $i++) {
        try {
          $nmDiag = [string]$itemsDiag.Item($i).Current.Name
          if ($nmDiag.Length -gt 0) { $namesNow += $nmDiag.Substring(0, [Math]::Min(80, $nmDiag.Length)) }
          try {
            $sel = $itemsDiag.Item($i).GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
            if ($sel.Current.IsSelected) { $selectedNow += $nmDiag.Substring(0, [Math]::Min(80, $nmDiag.Length)) }
          } catch { }
        } catch { }
      }
    }
    $srcName = ''
    try { $srcName = [string]$src.Current.Name } catch { }
    $diag = ('src=' + $SourcePrototype + '/matched=' + $srcName + '/selected=' + ($selectedNow -join '|') + '/items=' + ($namesNow -join '|'))
    $start = ById 'aid_StartChangePrototypeAll' 3000
    if ($start -eq $null) { Emit 'rep-source' 'fail' ('change-all-missing;' + $diag); exit 1 }
    if (-not $start.Current.IsEnabled) { Emit 'rep-source' 'fail' ('change-all-disabled;' + $diag); exit 1 }
    $start.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 1500
    Emit 'rep-source' 'ok' ("source=" + $SourcePrototype)
  } else {
    $start = ById 'aid_StartChangePrototypeSelected' 3000
    if ($start -eq $null) { Emit 'rep-source' 'fail' 'change-selected-missing'; exit 1 }
    if (-not $start.Current.IsEnabled) { Emit 'rep-source' 'fail' 'change-selected-disabled-no-selection'; exit 1 }
    $start.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 1500
    Emit 'rep-source' 'ok' 'selection preserved'
  }

  $targetName = $PrototypeName
  if ([string]::IsNullOrWhiteSpace($targetName)) { $targetName = [IO.Path]::GetFileNameWithoutExtension($target) }
  if ([string]::IsNullOrWhiteSpace($targetName)) {
    # Without an imported IES the file name cannot imply a product name, so
    # PrototypeName is mandatory. Otherwise Find-Prototype always misses and
    # the error reads "target-prototype-not-found", hiding the real cause
    # (the caller supplied neither an IES nor a target product name).
    Emit 'rep-target' 'fail' 'target-prototype-name-required-when-ies-empty'; exit 1
  }
  $dst = Find-Prototype $targetName
  if ($dst -eq $null) { Emit 'rep-target' 'fail' 'target-prototype-not-found'; exit 1 }
  try { $dst.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() } catch { Emit 'rep-target' 'fail' 'target-select-failed'; exit 1 }
  Start-Sleep -Milliseconds 1500
  Emit 'rep-target' 'ok' ("target=" + $targetName)

  $exec = ById 'ExecutePrototypeChange' 3000
  if ($exec -eq $null) { Emit 'rep-apply' 'fail' 'apply-button-missing'; exit 1 }
  if (-not $exec.Current.IsEnabled) { Emit 'rep-apply' 'fail' 'apply-disabled'; exit 1 }
  $exec.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  Start-Sleep -Milliseconds 3000
  Emit 'rep-apply' 'ok'

  # 2026-11-25 measured on the real machine: after ExecutePrototypeChange DIALux
  # shows a confirmation notice ("N components replaced"). While it is up, the
  # Save button's Invoke throws "unrecognized error": rep-save crashes, the
  # project is NOT written back (byte count and mtime unchanged) -- the worst
  # kind of failure, because the steps look green while the disk did not move.
  # So dismiss it before saving. Close-Popups only touches non-main windows of
  # this process: #32770 gets id=2, others try ButtonClose then WM_CLOSE.
  Close-Popups

  $save = ById 'Save' 3000
  if ($save -eq $null) { Emit 'rep-save' 'fail' 'save-btn-missing'; exit 1 }
  try {
    $save.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  } catch {
    Emit 'rep-save' 'fail' ('save-invoke-failed: ' + $_.Exception.Message.Substring(0, [Math]::Min(120, $_.Exception.Message.Length)))
    exit 1
  }
  Start-Sleep -Milliseconds 3000
  Emit 'rep-save' 'ok'
  Emit 'rep-done' 'ok'
  exit 0
}

# ---------------------------------------------------------------- 3) select prototype
$btn = ById 'LuminaireCatalogButton' 3000
if ($btn -eq $null) { Emit 'lum-select' 'fail' 'catalog-btn-missing'; exit 1 }
# Same outcome-driven open as rep-source (see the 2026-12-11 note there).
$lb = ById 'CatalogListBox' 1200
for ($try = 0; $try -lt 3 -and $lb -eq $null; $try++) {
  try { $btn.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() } catch { }
  Start-Sleep -Milliseconds 1800
  $lb = ById 'CatalogListBox' 4000
}
if ($lb -eq $null) { Emit 'lum-select' 'fail' 'catalog-listbox-missing'; exit 1 }
# find the matching ListItem
$selId = ''
if ($PrototypeName -ne '') { $selId = $PrototypeName }
else {
  # derive: strip extension, use LUMCAT-style basename guess
  $selId = [IO.Path]::GetFileNameWithoutExtension($target)
}
# 厂商前缀问题：文件名常带厂商前缀（opple_LEDPanelRc-...），而 CatalogListBox
# 条目名不带（LEDPanelRc-...）。构造候选匹配串：原串 + 去掉首段下划线前缀的串。
$candIds = @($selId)
if ($selId -match '^[^_]+_(.+)$') { $candIds += $Matches[1] }
$items = $lb.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)
$hit = $null
foreach ($cand in $candIds) {
  if ($hit -ne $null) { break }
  for ($i=0; $i -lt $items.Count; $i++) {
    $nm = $items.Item($i).Current.Name
    if ($nm -match [regex]::Escape($cand)) { $hit = $items.Item($i); break }
  }
}
if ($hit -eq $null) {
  # fallback: select the first ListItem containing a ".IES"/"no data" token
  for ($i=0; $i -lt $items.Count; $i++) {
    $nm = $items.Item($i).Current.Name
    if ($nm -match '\.IES|\([A-Za-z0-9]+\)') { $hit = $items.Item($i); break }
  }
}
if ($hit -eq $null) {
  try { $btn.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() } catch { }
  Emit 'lum-select' 'fail' 'prototype-not-found'
  exit 1
}
try { $hit.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select(); Start-Sleep -Milliseconds 1500 } catch { }
try { $btn.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() } catch { }
Emit 'lum-select' 'ok'

# ---------------------------------------------------------------- 4) arrange
$af = ById 'aid_ArrangementFromSpace' 3000
if ($af -eq $null) { Emit 'lum-arrange' 'fail' 'arrange-btn-missing'; exit 1 }
$af.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Start-Sleep -Milliseconds 3000
if ($CountX -gt 0 -and $CountY -gt 0) {
  $ex = ById 'ElementCountX' 2500
  $ey = ById 'ElementCountY' 2500
  if ($ex -ne $null -and $ey -ne $null) {
    try {
      $ex.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue([string]$CountX)
      $ey.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue([string]$CountY)
      Start-Sleep -Milliseconds 1500
    } catch { }
  }
}
$nameEl = ById 'ArrangementObjectName' 2000
if ($nameEl -ne $null) {
  try { $v = $nameEl.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value; Emit 'lum-arrange' 'ok' ("arr=" + $v) } catch { Emit 'lum-arrange' 'ok' '' }
} else { Emit 'lum-arrange' 'ok' '' }

# ---------------------------------------------------------------- 5) save
$save = ById 'Save' 3000
if ($save -eq $null) { Emit 'lum-save' 'fail' 'save-btn-missing'; exit 1 }
$save.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Start-Sleep -Milliseconds 3000
Emit 'lum-save' 'ok'
Emit 'lum-done' 'ok'
exit 0