# dialux_driver.ps1 -- drive DIALux evo through UI Automation.
#
# ASCII ONLY. PowerShell 5.1 reads a UTF-8 .ps1 as GBK, so any CJK character in
# this file turns into a ParserError at a random later brace. Do not add Chinese
# comments here; put the Chinese explanations in driver.py instead.
#
# Verified chain (DIALux evo 14.0 / 5.14.0.5):
#   File (expand) -> Import (expand) -> ImportStf (invoke)
#   -> file dialog: set filename Edit, click Open (AutomationId '1')
#   -> main toolbar Save (AutomationId 'Save')
#
# Every step prints one machine-readable line to stdout:
#   STEP <name> <ok|fail> <detail>
# driver.py parses those lines; nothing else on stdout is contractual.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$StfPath,
    [string]$ProcessName = 'DIALux_x64',
    # 0 = pick by name (old behaviour); >0 = operate on exactly this process.
    # A WMI-launched evo exposes a 76x35 helper as its "main window", so a
    # name-based lookup plus MainWindowHandle points at the wrong element.
    [int]$TargetPid = 0,
    [int]$TimeoutMs = 15000
)

$ErrorActionPreference = 'Stop'

# Both assemblies are required. UIAutomationClient alone does not bring in
# TreeScope / ControlType, which fails with "cannot find type [TreeScope]".
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

# Win32 fallbacks. Needed because DIALux's file dialog exposes no UIA patterns
# (see the file-dialog section) and because SetForegroundWindow has no UIA
# equivalent. All documented user32 entry points.
Add-Type -Namespace Win -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool AttachThreadInput(int idAttach, int idAttachTo, bool fAttach);
[DllImport("kernel32.dll")] public static extern int GetCurrentThreadId();
[DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr h, int id);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
[DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, ref int pid);
[DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string cls, string title);
[DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern bool SetWindowText(IntPtr h, string s);
[DllImport("user32.dll", EntryPoint="SendMessage")] public static extern IntPtr SendMessage(IntPtr h, int msg, IntPtr w, IntPtr l);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int nCmdShow);
[DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
[DllImport("user32.dll", CharSet=CharSet.Auto, EntryPoint="GetWindowText")] public static extern int GetWindowTextStr(IntPtr h, System.Text.StringBuilder s, int n);
[DllImport("user32.dll", CharSet=CharSet.Auto, EntryPoint="SendMessageTimeout")] public static extern IntPtr SendMessageTimeout(IntPtr h, int msg, IntPtr w, IntPtr l, uint flags, uint timeout, out IntPtr result);
'@

function Emit([string]$name, [string]$status, [string]$detail = '') {
    Write-Output ("STEP {0} {1} {2}" -f $name, $status, $detail)
}

function Fail([string]$name, [string]$detail) {
    # Failure paths used to leave the modal file dialog on screen (measured
    # 2026-10-19 E2: both failed runs kept it open), and a visible modal
    # collapses the main window's UIA tree (310 -> 3), so the NEXT attempt
    # starts blind. Best effort only: dismiss our own process' dialog, never
    # fatal, never assumed present (early failures happen before Find-FileDialog
    # exists -- hence the try/catch).
    try {
        if ($script:proc -ne $null) {
            $hAny = Find-FileDialog $script:proc.Id 400
            if ($hAny -ne [IntPtr]::Zero) {
                $hc = [Win.U]::GetDlgItem($hAny, 2)
                if ($hc -ne [IntPtr]::Zero) {
                    [void][Win.U]::SendMessage($hc, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
                }
            }
        }
    } catch { }
    Emit $name 'fail' $detail
    exit 1
}

# Poll for a descendant carrying this AutomationId. Polling (not a single
# FindFirst) because menus materialise their children only after the parent
# expands, and the file dialog appears asynchronously.
function Find-ById($root, [string]$id, [int]$timeout = 0) {
    if ($timeout -le 0) { $timeout = $TimeoutMs }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $timeout) {
        $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($el -ne $null) { return $el }
        Start-Sleep -Milliseconds 150
    }
    return $null
}

function Invoke-El($el) {
    $p = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $p.Invoke()
}

function Expand-El($el) {
    $p = $el.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    $p.Expand()
}

# ---- readback helpers for the filename field (added 2026-10-20, review round)
#
# Gate rule for every fill in this file: a read only counts when the text it
# returns actually CARRIES the path we wrote. A bare non-empty read (stale
# text, or a control that mirrors nothing) must never be mistaken for landing,
# and a path that shows up TWICE is the double-paste symptom and must fail
# before any click (2026-10-20: the doubled path raised 'file name invalid'
# and the unbounded BM_CLICK then blocked for 300/240/240 s).
function Field-Has([string]$t, [string]$p) {
    if ([string]::IsNullOrEmpty($t)) { return $false }
    return ($t.IndexOf($p, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
}

function Field-Count([string]$t, [string]$p) {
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

# Second gate: read the field through UIA. The Win32 read of an edit control
# that lives in ANOTHER process can come back empty while the text renders
# (measured 2026-10-20: every run fell through to the SetWindowText fallback),
# and this dialog's UIA Name tree does show the field text (the review
# receipt's dump read the doubled path from here). Returns '' when nothing
# carries the needle -- the caller still runs Field-Has on the result.
function Read-FieldUiA($hDlg, [string]$needle) {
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

# A visible #32770 in DIALux that is NOT our file dialog: it has an OK button
# (id 1) but no filename box (id 1148) -- that is the 'file name invalid'
# TaskDialog raised by the Open handler. Only called after a bounded click.
function Find-ErrorModal([int]$ownerPid, [int]$timeout) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $timeout) {
        $h = [IntPtr]::Zero
        while ($true) {
            $h = [Win.U]::FindWindowEx([IntPtr]::Zero, $h, '#32770', [NullString]::Value)
            if ($h -eq [IntPtr]::Zero) { break }
            $wpid = 0
            [void][Win.U]::GetWindowThreadProcessId($h, [ref]$wpid)
            if ($wpid -ne $ownerPid) { continue }
            if (-not [Win.U]::IsWindowVisible($h)) { continue }
            if ([Win.U]::GetDlgItem($h, 1) -eq [IntPtr]::Zero) { continue }
            if ([Win.U]::GetDlgItem($h, 1148) -ne [IntPtr]::Zero) { continue }
            return $h
        }
        Start-Sleep -Milliseconds 150
    }
    return [IntPtr]::Zero
}

# ---------------------------------------------------------------- attach

if (-not (Test-Path -LiteralPath $StfPath)) { Fail 'attach' 'stf-missing' }
$full = (Resolve-Path -LiteralPath $StfPath).Path

if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    # Stale target pid (a launch that restarted DIALux leaves the old pid behind,
    # e.g. no-window-process after the pipeline's launch): fall back to name lookup.
    if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
    $cands = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue)
    $proc = $cands | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($proc -eq $null -and $cands.Count -gt 0) {
        # MainWindowHandle = 0 does NOT mean "no window": a WMI-launched evo
        # has no resolvable main window. Fall back to any process and let the
        # "largest top-level element" check below decide.
        $proc = $cands | Select-Object -First 1
    }
}
if ($proc -eq $null) { Fail 'attach' 'no-window-process' }

$root = [System.Windows.Automation.AutomationElement]::RootElement
$pidCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
# Never trust the first top-level window: under WMI launch the OS lists a
# 76x35 helper first and FindFirst would return it instead of the real frame.
# Take every top-level window owned by the pid and keep the largest.
$main = $null
$mainArea = 0
$kids = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pidCond)
for ($ki = 0; $ki -lt $kids.Count; $ki++) {
    $ke = $kids.Item($ki)
    try {
        $kr = $ke.Current.BoundingRectangle
        $ka = [double]$kr.Width * [double]$kr.Height
        if ($ka -gt $mainArea) { $mainArea = $ka; $main = $ke }
    } catch { }
}
if ($main -eq $null) { Fail 'attach' 'main-window-not-found' }
Emit 'attach' 'ok' ("pid=" + $proc.Id)

# Restore + foreground. Not needed for Invoke/SetValue, but the screen recording
# needs DIALux visible, and a minimized window reports off-screen bounds
# (imageBounds x:-31993) which breaks any later screenshot.
try {
    $wp = $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
    $wp.SetWindowVisualState('Normal')
} catch { }
# SetForegroundWindow alone is unreliable: Windows refuses a foreground change
# requested by a process that does not already own the foreground, and it fails
# SILENTLY. Measured 2026-09-06: the run died at menu-import-stf because DIALux
# never actually became active, so the WPF popup never rendered its children and
# ImportStf stayed absent from the UIA tree for the full 15 s poll.
# The documented workaround is to attach our input queue to the current
# foreground thread first, which makes us a legitimate requester.
$hMain = [IntPtr]::Zero
try { $hMain = [IntPtr]$main.Current.NativeWindowHandle } catch { }
if ($hMain -eq [IntPtr]::Zero) { $hMain = [IntPtr]$proc.MainWindowHandle }
$fgOk = $false
for ($try = 0; $try -lt 5 -and -not $fgOk; $try++) {
    [void][Win.U]::ShowWindow($hMain, 9)   # SW_RESTORE: undo minimize/maximize
    [void][Win.U]::BringWindowToTop($hMain)
    $hFg = [Win.U]::GetForegroundWindow()
    $tidFg = 0
    if ($hFg -ne [IntPtr]::Zero) { [void][Win.U]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
    $tidMe = [Win.U]::GetCurrentThreadId()
    $attached = $false
    if ($tidFg -ne 0 -and $tidFg -ne $tidMe) {
        $attached = [Win.U]::AttachThreadInput($tidMe, $tidFg, $true)
    }
    [void][Win.U]::SetForegroundWindow($hMain)
    if ($attached) { [void][Win.U]::AttachThreadInput($tidMe, $tidFg, $false) }
    $sw0 = [Diagnostics.Stopwatch]::StartNew()
    while ($sw0.ElapsedMilliseconds -lt 2000) {
        Start-Sleep -Milliseconds 120
        if ([Win.U]::GetForegroundWindow() -eq $hMain) { $fgOk = $true; break }
    }
}
if (-not $fgOk) {
    # A desktop helper (Fences / desktop organizers etc.) can hold other
    # windows on top and refuse our foreground change. Give the human up to
    # 20 s to click DIALux once, then keep checking whether it became the
    # foreground window.
    $swWait = [Diagnostics.Stopwatch]::StartNew()
    while ($swWait.ElapsedMilliseconds -lt 20000) {
        Start-Sleep -Milliseconds 500
        if ([Win.U]::GetForegroundWindow() -eq $hMain) { $fgOk = $true; break }
    }
}
if ($fgOk) { Emit 'activate' 'ok' }
else { Fail 'activate' 'could-not-bring-dialux-to-foreground' }

# Baselines for the settled check, taken BEFORE the file dialog exists (while a
# modal is up the main window tree collapses to a handful of children, so a
# snapshot taken later is meaningless).
# $titleBefore kills the false pass where the already-open project's title
# already contains the STF stem (measured 2026-10-19: Contains() was true on
# its FIRST tick and the run went green over a scene that never re-imported).
# $treeBefore is the scene-rebuild probe: KANBAN measured the main window at
# 157 descendants on the start page vs 271 once a project is loaded, so a load
# that really lands moves this counter.
$titleBefore = ''
try { $titleBefore = [string]$main.GetCurrentPropertyValue(
    [System.Windows.Automation.AutomationElement]::NameProperty) } catch { }
$treeBefore = 0
try {
    $treeBefore = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                                [System.Windows.Automation.Condition]::TrueCondition).Count
} catch { }

# ---------------------------------------------------------------- menu

# WPF builds submenu items lazily and closes the whole menu the moment the window
# loses activation, so a single pass is not reliable enough for an unattended demo.
# Each attempt collapses File first (Expand on an already-expanded item can toggle
# it shut), then walks down and REQUIRES the next level to actually materialise.
$fileMenu = Find-ById $main 'File'
if ($fileMenu -eq $null) { Fail 'menu-file' 'not-found' }

$importMenu = $null
$importStf = $null
for ($attempt = 1; $attempt -le 3; $attempt++) {
    try { $fileMenu.GetCurrentPattern(
        [System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
    Start-Sleep -Milliseconds 200
    Expand-El $fileMenu
    Start-Sleep -Milliseconds 350
    $importMenu = Find-ById $main 'Import' 4000
    if ($importMenu -eq $null) { continue }
    Expand-El $importMenu
    Start-Sleep -Milliseconds 350
    $importStf = Find-ById $main 'ImportStf' 4000
    if ($importStf -ne $null) { break }
}
if ($importMenu -eq $null) { Fail 'menu-file' 'import-never-appeared-after-3-tries' }
Emit 'menu-file' 'ok'
Emit 'menu-import' 'ok'
if ($importStf -eq $null) { Fail 'menu-import-stf' 'not-found-after-3-tries' }
Invoke-El $importStf
Emit 'menu-import-stf' 'ok'

# ---------------------------------------------------------------- file dialog
#
# UIA is useless for this dialog, twice over. Probed 2026-09-05:
#   (a) all 37 descendants come back as ControlType.Pane with an EMPTY
#       supported-pattern list -- no ValuePattern to set the filename, no
#       InvokePattern to press Open;
#   (b) polling UIA for AutomationId '1' races the dialog's HWND binding and
#       returns an element whose NativeWindowHandle is still 0.
# Win32 sees the same dialog correctly -- a plain #32770 with the classic
# common-dialog control ids:
#     GetDlgItem(hDlg, 1)    -> Button        "Open"
#     GetDlgItem(hDlg, 2)    -> Button        "Cancel"
#     GetDlgItem(hDlg, 1148) -> ComboBoxEx32  filename field
#     GetDlgItem(hDlg, 1136) -> ComboBox      file-type filter
# So this whole section is Win32: find the dialog by structural signature
# (a visible #32770 in our process that owns both control 1 and control 1148),
# never by title -- the title is Chinese and this file must stay ASCII.
#
# GOTCHA: pass [NullString]::Value, never $null, for a P/Invoke string that
# must be a NULL pointer. PowerShell marshals $null as an EMPTY STRING, so
# FindWindowEx(..., $null) silently matches only windows with a blank title
# and returns 0 for every real dialog. Cost us three failed real-machine runs.

function Find-FileDialog([int]$ownerPid, [int]$timeout) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $timeout) {
        $h = [IntPtr]::Zero
        while ($true) {
            $h = [Win.U]::FindWindowEx([IntPtr]::Zero, $h, '#32770', [NullString]::Value)
            if ($h -eq [IntPtr]::Zero) { break }
            $wpid = 0
            [void][Win.U]::GetWindowThreadProcessId($h, [ref]$wpid)
            if ($wpid -ne $ownerPid) { continue }
            if (-not [Win.U]::IsWindowVisible($h)) { continue }
            if ([Win.U]::GetDlgItem($h, 1) -eq [IntPtr]::Zero) { continue }
            if ([Win.U]::GetDlgItem($h, 1148) -eq [IntPtr]::Zero) { continue }
            return $h
        }
        Start-Sleep -Milliseconds 150
    }
    return [IntPtr]::Zero
}

$hDlg = Find-FileDialog $proc.Id 10000
if ($hDlg -eq [IntPtr]::Zero) { Fail 'dialog' 'file-dialog-not-found' }
$hOpen = [Win.U]::GetDlgItem($hDlg, 1)
Emit 'dialog' 'ok' ("hdlg=" + $hDlg)

# The filename field is a ComboBoxEx32; WM_SETTEXT has to land on the inner Edit,
# so descend ComboBoxEx32 -> ComboBox -> Edit and write BOTH levels.
#
# Measured 2026-09-05 on the live dialog:
#   SetWindowText(ComboBoxEx32) -> combo text set, inner Edit still EMPTY
#   SendMessage(Edit, WM_SETTEXT) -> no effect at all
#   SetWindowText(Edit)         -> Edit text set
# Only SetWindowText works, and the two controls do not mirror each other, so
# write both and accept either one reading back non-empty.
$hCombo = [Win.U]::GetDlgItem($hDlg, 1148)
if ($hCombo -eq [IntPtr]::Zero) { Fail 'dialog-filename' 'no-1148' }
$hEdit = [Win.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'Edit', [NullString]::Value)
if ($hEdit -eq [IntPtr]::Zero) {
    $hInner = [Win.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'ComboBox', [NullString]::Value)
    if ($hInner -ne [IntPtr]::Zero) {
        $hEdit = [Win.U]::FindWindowEx($hInner, [IntPtr]::Zero, 'Edit', [NullString]::Value)
    }
}

# Fill the field with CLIPBOARD + WM_PASTE; SetWindowText is only the fallback.
# Measured 2026-10-19 (E phase 2, cold start):
#   SetWindowText  -> text reads back, the field never RENDERS, BM_CLICK inert;
#   typed input    -> rewritten by the local IME (ASCII path comes back as
#                     full-width punctuation; TaskDialog reports the mangled path);
#   clipboard paste -> renders and works (1 s to disk on the save dialog).
# WM_PASTE is a control message, so no focus / foreground / IME dance; the
# clipboard is restored right after the paste returns.
#
# Measured 2026-10-20 (review round): WM_PASTE sent to BOTH the ComboBoxEx and
# its inner Edit wrote the SAME path twice into the same edit box
# (D:\...\room.stfD:\...\room.stf) -> DIALux raised 'file name invalid' ->
# the click below blocked until the run was killed. Paste exactly ONE target:
# the inner Edit owns the text, the combo only forwards to it.
$via = 'clipboard'
$oldClip = $null
$clipOk = $false
try { $oldClip = Get-Clipboard -Raw; $clipOk = $true } catch { }
try {
    Set-Clipboard -Value $full
    $pasteTarget = if ($hEdit -ne [IntPtr]::Zero) { $hEdit } else { $hCombo }
    [void][Win.U]::SendMessage($pasteTarget, 0x0302, [IntPtr]::Zero, [IntPtr]::Zero)   # WM_PASTE, single target
    Start-Sleep -Milliseconds 250
} catch { }
if ($clipOk) { try { Set-Clipboard -Value $oldClip } catch { } }   # restore the user's clipboard

# Read it back -- two polled gates, both demanding the real path. The old code
# did ONE read 250 ms after the paste; it came back empty every run on
# 2026-10-20, so the fallback always fired (via=settext-fallback in the
# receipt) even though the paste had already landed.
$got = ''
for ($gi = 0; $gi -lt 6 -and $got.Length -eq 0; $gi++) {
    if ($gi -gt 0) { Start-Sleep -Milliseconds 250 }
    foreach ($h in @($hCombo, $hEdit)) {
        if ($h -eq [IntPtr]::Zero) { continue }
        $sb = New-Object System.Text.StringBuilder 1024
        [void][Win.U]::GetWindowTextStr($h, $sb, 1024)
        $t = $sb.ToString()
        if (Field-Has $t $full) { $got = $t; break }
    }
}
if ($got.Length -eq 0) {
    $uia = Read-FieldUiA $hDlg $full
    if (Field-Has $uia $full) { $got = $uia }
}
if ($got.Length -gt 0 -and (Field-Count $got $full) -gt 1) {
    # Doubled path: refuse to press Open on it. This is the 2026-10-20 symptom
    # caught BEFORE the click -- failing here costs seconds, not a whole run.
    Fail 'dialog-filename' ("filename-duplicated len=" + $got.Length)
}
if ($got.Length -eq 0) {
    # Fallback: the historical double-layer SetWindowText (still right on some
    # builds). Both gates already saw nothing, so one more write cannot
    # duplicate what no gate could find.
    [void][Win.U]::SetWindowText($hCombo, $full)
    if ($hEdit -ne [IntPtr]::Zero) { [void][Win.U]::SetWindowText($hEdit, $full) }
    Start-Sleep -Milliseconds 250
    foreach ($h in @($hCombo, $hEdit)) {
        if ($h -eq [IntPtr]::Zero) { continue }
        $sb2 = New-Object System.Text.StringBuilder 1024
        [void][Win.U]::GetWindowTextStr($h, $sb2, 1024)
        $t2 = $sb2.ToString()
        if (Field-Has $t2 $full) { $got = $t2; break }
    }
    if ($got.Length -eq 0) {
        $uia2 = Read-FieldUiA $hDlg $full
        if (Field-Has $uia2 $full) { $got = $uia2 }
    }
    if ($got.Length -gt 0) { $via = 'settext-fallback' }
}
if ($got.Length -eq 0) { Fail 'dialog-filename' 'filename-fill-had-no-effect' }
Emit 'dialog-filename' 'ok' ("via=" + $via)

# Press Open -- BOUNDED. 2026-10-20: SendMessage(BM_CLICK) with no time limit
# blocked forever while the 'file name invalid' modal ran its own message loop
# inside the button handler; three runs died at 300/240/240 s and emitted no
# STEP line at all. SendMessageTimeout with SMTO_ABORTIFHUNG (2) caps the wait
# at 3 s; a zero return means the handler is stuck, so go look for that modal
# and fail in words (and dismiss it) instead of hanging the action.
$BM_CLICK = 0x00F5
$cbRes = [IntPtr]::Zero
$sent = [Win.U]::SendMessageTimeout($hOpen, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero, 2, 3000, [ref]$cbRes)
if ($sent -eq [IntPtr]::Zero) {
    $modal = Find-ErrorModal $proc.Id 1500
    if ($modal -ne [IntPtr]::Zero) {
        $okBtn = [Win.U]::GetDlgItem($modal, 1)
        if ($okBtn -ne [IntPtr]::Zero) {
            $cbRes2 = [IntPtr]::Zero
            [void][Win.U]::SendMessageTimeout($okBtn, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero, 2, 1000, [ref]$cbRes2)
        }
        Fail 'import' 'error-modal-after-open (DIALux rejected the filename)'
    }
    Fail 'import' 'bm-click-timeout-or-hung'
}
Emit 'import' 'ok'

# Import is silent: no dialog, no status text. Two signals, in two phases:
#   phase 1 -- the window title gains the STF stem AND differs from the
#              pre-import title (the classic signal, kept as the fast path);
#   phase 2 -- measured 2026-10-19 E2: with an already-open project whose title
#              already contains $stem, the old Contains() check passed on its
#              first tick and reported success over an untouched scene (the
#              project file then grew by only 16 bytes = timestamp). Phase 2
#              runs only when phase 1 missed, AFTER the dialog is dismissed,
#              and requires the title to move OR the main window's descendant
#              count to move (scene rebuild, KANBAN 157 -> 271 evidence).
$stem = [IO.Path]::GetFileNameWithoutExtension($full)
$sw = [Diagnostics.Stopwatch]::StartNew()
$titled = $false
$settledVia = 'title'
$phase1Ms = [int]($TimeoutMs * 0.4)
while ($sw.ElapsedMilliseconds -lt $phase1Ms) {
    Start-Sleep -Milliseconds 300
    try {
        $t = $main.GetCurrentPropertyValue(
            [System.Windows.Automation.AutomationElement]::NameProperty)
        if ($t -is [string] -and $t.Contains($stem) -and $t -ne $titleBefore) { $titled = $true; break }
    } catch { }
}

# Clean up after ourselves. Measured 2026-09-06: BM_CLICK on the Open button does
# perform the import (title changes, scene rebuilds) but the dialog window is NEVER
# DESTROYED -- it stays on screen above the DIALux main window with our path still in
# the filename field, so it looks exactly like the run is stuck on "import STF".
# Presumably BM_CLICK bypasses the normal input path the modern IFileDialog needs to
# dismiss itself.
# The import has already landed (the title changed), so pressing Cancel (control 2)
# only removes the window; it undoes nothing.
# This MUST happen before save: a visible modal dialog collapses the main window's
# UIA descendant count from 310 to 3, and Save would then not be found.
if ([Win.U]::IsWindowVisible($hDlg)) {
    $hCancel = [Win.U]::GetDlgItem($hDlg, 2)
    if ($hCancel -ne [IntPtr]::Zero) {
        [void][Win.U]::SendMessage($hCancel, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero)
    }
    $sw2 = [Diagnostics.Stopwatch]::StartNew()
    while ($sw2.ElapsedMilliseconds -lt 3000) {
        Start-Sleep -Milliseconds 150
        if (-not [Win.U]::IsWindowVisible($hDlg)) { break }
    }
    if ([Win.U]::IsWindowVisible($hDlg)) { Fail 'import-settled' 'dialog-still-on-screen' }
}

if (-not $titled) {
    # Phase 2: dialog already dismissed above, so the main window tree is whole
    # again. Require an observable change before we claim the scene was rebuilt.
    $treeNow = 0
    while ($sw.ElapsedMilliseconds -lt $TimeoutMs) {
        Start-Sleep -Milliseconds 400
        $t2 = ''
        try { $t2 = [string]$main.GetCurrentPropertyValue(
            [System.Windows.Automation.AutomationElement]::NameProperty) } catch { }
        try {
            $treeNow = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                                     [System.Windows.Automation.Condition]::TrueCondition).Count
        } catch { }
        if ($t2.Contains($stem) -and $t2 -ne $titleBefore) { $titled = $true; $settledVia = 'title'; break }
        if ($treeNow -ne $treeBefore) { $titled = $true; $settledVia = 'tree'; break }
    }
    if (-not $titled) {
        # Warm start (D1, 2026-12-11): an empty project is already open, so the
        # title already names a .evo and the STF import adds luminaires to the
        # 3D scene WITHOUT moving the main-window UIA descendant count. Neither
        # signal can fire; the caller re-checks the saved .evo element count
        # after this step. Hard-fail only the cold-start case (start page ->
        # project load MUST move title or tree).
        if ($treeBefore -lt 200 -and $titleBefore -notmatch '\.evo') {
            Fail 'import-settled' ("title-unchanged-and-tree-unchanged pre-title='{0}' pre-tree={1} post-tree={2}" -f
                ($titleBefore -replace '\s+', ' '), $treeBefore, $treeNow)
        }
        $settledVia = 'warm'
    }
}
Emit 'import-settled' 'ok' ("via=" + $settledVia)

# ---------------------------------------------------------------- save

$saveBtn = Find-ById $main 'Save'
if ($saveBtn -eq $null) { Fail 'save' 'button-not-found' }
Invoke-El $saveBtn
Start-Sleep -Milliseconds 1500
Emit 'save' 'ok'

Emit 'done' 'ok'
exit 0
