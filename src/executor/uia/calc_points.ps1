# ASCII ONLY. Place calculation POINTS at exact coordinates inside a running DIALux evo.
#
# Why points instead of surfaces (decided 2026-12-07, user):
#   irregular tables (a cross table made of four identical L modules separated by real
#   partitions) do not get a precise calculation surface.  One point per module, judge
#   the illuminance AT that point, do not judge uniformity.  Big tables (meeting table)
#   keep using calculation surfaces.
#
# Verified 2026-12-08 on evo 14.1 (D:\dev\dialux-compiler\docs\calc_point_automation_20261208.md):
#   * placement: invoke aid_NewPointCalculationObject, then ONE canvas click;
#   * afterwards exactly five writable fields: ObjectName, ObjectDescription,
#     Positioning_X / _Y / _Z -- no Rotation at all (a point has no orientation);
#   * values read back exactly (2.34 / 1.37 / 0.75);
#   * the result panel gets its own row: ResultsMonitorPointResult = "856 lx" and
#     PointUniformityAverage = "-" (evo itself does not give a point a U0).
#
# Idempotent by name, FAIL CLOSED (-Dedupe, default OFF so today's behaviour is
# unchanged).  Placing is additive: running this twice stacks duplicate points.
# So before the placement loop (-Dedupe only) the names in the results monitor are
# collected, and every plan row whose name is already a CALCULATION POINT is
# skipped:  STEP p<N>-skip ok name=<name>
#
# A name counts only when its row ALSO carries ResultsMonitorPointResult.  Surfaces
# live in the same panel and are named from the same furniture ids, so a name-only
# match would let a point row be skipped because a SURFACE of that name exists --
# and "all rows skipped" is success, so the run would report success having created
# nothing.
#
# Verified 2026-12-08 on the real machine: those rows exist only if a calculation
# ran IN THIS SESSION; a project reopened with saved results has an EMPTY panel.
# So "count=0" is not "nothing there", it is "cannot see".  With -Dedupe, zero
# usable point rows stops the run (STEP existing fail nothing-visible, exit 1)
# unless the caller passes -AllowEmptyPanel to assert that empty really means empty.
#
# Caller rule (decided 2026-12-08 after that run):
#   * a project this pipeline just created -> do NOT pass -Dedupe (nothing to
#     dedupe, and it avoids the nothing-visible trap);
#   * a rerun on an existing project -> -Dedupe, plus -AllowEmptyPanel ONLY when
#     the caller knows a calculation already ran in this session.
#
# Save is judged by the frame title AFTER the Save, never before it: the pre-save
# read can be stale (2026-12-08: two placements just landed and the title still had
# no '*'), so no "it was already clean" claim is made.  While the document is dirty
# the title carries a '*' (anywhere -- Windows file names cannot contain '*', and
# it can sit inside a bracketed document part):
#   STEP save ok detail=star-cleared      (the title is clean after Save)
#   STEP save fail still-dirty:<title>    (the '*' is still there after the wait)
#   STEP save fail title-unreadable
#   STEP save fail save-button-missing
#
# Input (-PlanPath): {"points":[{"name":"T-026-A","x":2.34,"y":1.37,"z":0.75}, ...]}
# STEP contract: plan / nav / existing(-Dedupe) / p<N> / p<N>-retry / p<N>-skip / save / point-done
param(
    [Parameter(Mandatory = $true)][string]$PlanPath,
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [int]$TimeoutMs = 8000,
    [switch]$Save,
    [string]$StatePath = '',
    [int]$SaveWaitMs = 8000,
    [switch]$Dedupe,
    [switch]$AllowEmptyPanel
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class CP2 {
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, IntPtr e);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h, int x, int y, int w, int ht, bool repaint);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
    public delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
}
"@

# ---- where-are-we marks (read by Python only after a timeout) ----------------
$script:MarkPath = $StatePath
$script:MarkT0 = [System.Diagnostics.Stopwatch]::StartNew()
function Mark([string]$label) {
    if ([string]::IsNullOrEmpty($script:MarkPath)) { return }
    try {
        [System.IO.File]::WriteAllText($script:MarkPath,
            ($label + ' ' + $script:MarkT0.ElapsedMilliseconds),
            [System.Text.Encoding]::ASCII)
    } catch { }
}
function Emit([string]$name, [string]$status, [string]$detail = '') {
    [Console]::Out.WriteLine(("STEP {0} {1} {2}" -f $name, $status, $detail))
    [Console]::Out.Flush()
}
function Fail([string]$name, [string]$detail) { Emit $name 'fail' $detail; exit 1 }
Mark 'boot'

# ---- process and real frame -------------------------------------------------
if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
} else {
    $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
            Sort-Object StartTime -Descending | Select-Object -First 1
}
if ($proc -eq $null) { Fail 'init' 'no-window-process' }

# UIA may expose only a 160x28 stub for a WMI-launched evo; EnumWindows sees the
# real frame, so take the handle by title and go FromHandle.
$script:hit = [IntPtr]::Zero
$script:pidWant = $proc.Id
$cb = [CP2+EnumProc]{
    param($h, $l)
    $wp = 0
    [void][CP2]::GetWindowThreadProcessId($h, [ref]$wp)
    if ($wp -eq $script:pidWant -and [CP2]::IsWindowVisible($h)) {
        $sb = New-Object System.Text.StringBuilder 512
        [void][CP2]::GetWindowTextW($h, $sb, 512)
        if ($sb.ToString() -like '*DIALux evo*') { $script:hit = $h; return $false }
    }
    return $true
}
[void][CP2]::EnumWindows($cb, [IntPtr]::Zero)
$hMain = $script:hit
if ($hMain -eq [IntPtr]::Zero) { Fail 'init' 'main-window-not-found' }
$main = [System.Windows.Automation.AutomationElement]::FromHandle($hMain)
if ($main -eq $null) { Fail 'init' 'from-handle-failed' }

# A WMI-launched evo comes up 160x28. Maximise it, and if that does not take,
# move it to the work area: canvas clicks are fractions of this rectangle, so a
# 160x28 frame would make every click land on the tool strip.
[void][CP2]::ShowWindow($hMain, 3)
Start-Sleep -Milliseconds 600
$rb = $main.Current.BoundingRectangle
if ($rb.Width -lt 800 -or $rb.Height -lt 600) {
    $sw = [CP2]::GetSystemMetrics(0)
    $sh = [CP2]::GetSystemMetrics(1)
    [void][CP2]::MoveWindow($hMain, 0, 0, $sw, $sh, $true)
    Start-Sleep -Milliseconds 800
    $rb = $main.Current.BoundingRectangle
}
[void][CP2]::SetForegroundWindow($hMain)
Start-Sleep -Milliseconds 700
Emit 'init' 'ok' ("frame=" + [int]$rb.Width + "x" + [int]$rb.Height)

function ById([string]$id, [int]$ms = 0) {
    if ($ms -le 0) { $ms = $TimeoutMs }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        $el = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($el -ne $null) { return $el }
        Start-Sleep -Milliseconds 100
    }
    return $null
}
function SetValText($el, [string]$v) {
    if ($el -eq $null) { return $false }
    try {
        $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($v)
        return $true
    } catch { return $false }
}
function ReadVal($el) {
    if ($el -eq $null) { return '' }
    try { return $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
    catch { return '' }
}
function ValueClose($el, [double]$want) {
    $num = 0.0
    if (-not [double]::TryParse([string](ReadVal $el), [ref]$num)) { return $false }
    return ([math]::Abs($num - $want) -le 0.002)
}
function AnswerDialogs() {
    $hits = 0
    for ($k = 0; $k -lt 3; $k++) {
        $info = ById 'InformationBox' 600
        if ($info -eq $null) { break }
        $yes = ById 'Yes' 800
        if ($yes -ne $null) {
            try { $yes.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $hits++ } catch { }
        }
        Start-Sleep -Milliseconds 900
    }
    return $hits
}
function AnswerYesByName() {
    for ($k = 0; $k -lt 6; $k++) {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Button)
        $bs = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        for ($i = 0; $i -lt $bs.Count; $i++) {
            $b = $bs.Item($i)
            try {
                if ([string]$b.Current.Name -eq $script:NM_YES) {
                    $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                    Start-Sleep -Milliseconds 1200
                    return $true
                }
            } catch { }
        }
        Start-Sleep -Milliseconds 300
    }
    return $false
}
function ClickCanvas([double]$fx, [double]$fy) {
    # Refuse to click unless DIALux owns the foreground: a stray click on the
    # user's desktop is worse than a failed run.
    [void][CP2]::ShowWindow($hMain, 3)
    Start-Sleep -Milliseconds 300
    [void][CP2]::SetForegroundWindow($hMain)
    Start-Sleep -Milliseconds 600
    $fg = [CP2]::GetForegroundWindow()
    $fpid = 0
    [void][CP2]::GetWindowThreadProcessId($fg, [ref]$fpid)
    if ($fpid -ne $proc.Id) { return $false }
    $rb2 = $main.Current.BoundingRectangle
    $tx = [int]($rb2.X + $rb2.Width * $fx)
    $ty = [int]($rb2.Y + $rb2.Height * $fy)
    [void][CP2]::SetCursorPos($tx, $ty)
    Start-Sleep -Milliseconds 200
    [CP2]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 70
    [CP2]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
    return $true
}

# ---- frame title: the honest "is this file saved" signal --------------------
function FrameTitle() {
    $sb = New-Object System.Text.StringBuilder 512
    $n = [CP2]::GetWindowTextW($hMain, $sb, 512)
    if ($n -gt 0) { return $sb.ToString() }
    try {
        $t = [string]$main.Current.Name
        if (-not [string]::IsNullOrEmpty($t)) { return $t }
    } catch { }
    return ''
}
function TitleDirty() {
    # evo marks an unsaved document with a '*'.  Windows file names cannot contain
    # '*', so ANY '*' in the title means dirty -- not only a trailing one: it can
    # sit inside a bracketed document part ("[plan.evo*] - DIALux evo").  A
    # trailing-only test reads that title as clean and reports a false
    # "star-cleared" on an unsaved project.  Same predicate as calc_surfaces.ps1.
    # $null = title unreadable, which must never be reported as "saved".
    $t = FrameTitle
    if ([string]::IsNullOrEmpty($t)) { return $null }
    return ($t.IndexOf('*') -ge 0)
}

# ---- labels as char codes (keep this file pure ASCII) -----------------------
$NM_POINT = -join ([char[]]@(0x8BA1, 0x7B97, 0x70B9))   # calc point
$NM_YES   = -join ([char[]]@(0x662F))                    # "yes"

# ---- read the plan ---------------------------------------------------------
if (-not (Test-Path -LiteralPath $PlanPath)) { Fail 'plan' 'plan-file-missing' }
$planText = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8
try { $plan = $planText | ConvertFrom-Json } catch { Fail 'plan' 'plan-json-invalid' }
$points = @($plan.points)
if ($points.Count -eq 0) { Fail 'plan' 'no-points' }
Emit 'plan' 'ok' ("count=" + $points.Count)

# ---- ensure calculation object tool is active, then arm calculation point ----
function EnsureCalcObjectTool() {
    if ((ById 'aid_NewPointCalculationObject' 800) -ne $null) { return $true }
    $construction = ById 'MenuGotoConstructionMode' 6000
    if ($construction -ne $null) {
        try { $construction.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
        Start-Sleep -Milliseconds 300
        try { $construction.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand() } catch { }
        Start-Sleep -Milliseconds 800
        $tool = ById 'MenuGotoShowCalculationObjectTool' 6000
        if ($tool -ne $null) {
            try {
                $tool.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                Start-Sleep -Milliseconds 1500
                if ((ById 'aid_NewPointCalculationObject' 2500) -ne $null) { return $true }
            } catch { }
        }
    }
    return $false
}

function ArmPointType() {
    [void](EnsureCalcObjectTool)
    $liCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $lis = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $liCond)
    for ($i = 0; $i -lt $lis.Count; $i++) {
        $li = $lis.Item($i)
        try {
            if ([string]$li.Current.Name -eq $NM_POINT) {
                $li.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                Start-Sleep -Milliseconds 700
                return $true
            }
        } catch { }
    }
    return $false
}

Mark 'nav'
if (-not (ArmPointType)) { Emit 'nav' 'fail' 'point-type-item-missing'; exit 1 }
Emit 'nav' 'ok'

# ---- what is already in the project (name-based dedupe, -Dedupe only) -------
# The results monitor holds the rows; a row is a name cell (AutomationId
# ResultGroupName) followed by that group's result cells.  Only a group that also
# shows ResultsMonitorPointResult is a calculation POINT -- a surface group carries
# ResultsMonitorSurface* instead and must never make a point row skip.
function ScanExistingNames() {
    $names = @{}
    $script:listCount = 0
    $script:nameRows = 0
    $listCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::List)
    try {
        $lists = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $listCond)
    } catch { return $names }
    $script:listCount = $lists.Count
    for ($i = 0; $i -lt $lists.Count; $i++) {
        $cur = ''
        $kind = ''
        try {
            $els = $lists.Item($i).FindAll(
                [System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.Condition]::TrueCondition)
        } catch { continue }
        for ($j = 0; $j -lt $els.Count; $j++) {
            $el = $els.Item($j)
            $id = ''
            try { $id = [string]$el.Current.AutomationId } catch { continue }
            if ($id -eq 'ResultGroupName') {
                # A new group starts: close the previous one first.
                if ($cur.Length -gt 0 -and $kind -eq 'point') { $names[$cur] = $true }
                try { $cur = ([string]$el.Current.Name).Trim() } catch { $cur = '' }
                $script:nameRows = $script:nameRows + 1
                $kind = ''
                continue
            }
            if ($cur.Length -eq 0) { continue }
            # First decisive marker wins: a group that already showed itself as a
            # surface is never turned into a point later (a wrong "already there"
            # skips a row and a fully skipped run reports success; a wrong "not
            # there" only places a point that the panel will show next time).
            if ($kind -eq '') {
                if ($id -eq 'ResultsMonitorPointResult') {
                    $kind = 'point'
                } elseif ($id -like 'ResultsMonitorSurface*') {
                    $kind = 'surface'
                }
            }
        }
        if ($cur.Length -gt 0 -and $kind -eq 'point') { $names[$cur] = $true }
    }
    return $names
}

Mark 'existing'
$existing = @{}
if ($Dedupe) {
    $scanned = ScanExistingNames
    if ($scanned -ne $null) { $existing = $scanned }
    $where = "count=" + $existing.Count + " lists=" + $script:listCount + " rows=" + $script:nameRows
    if ($existing.Count -eq 0 -and -not $AllowEmptyPanel) {
        # Cannot see the panel != nothing is there.  Fail closed instead of
        # stacking a second set of points on top of the first.  Two different
        # diagnoses: no name row at all (panel not populated this session) vs
        # name rows that are all surfaces (the migration case) -- the counts say
        # which one it was.
        $why = 'nothing-visible'
        if ($script:nameRows -gt 0) { $why = 'no-point-rows' }
        Emit 'existing' 'fail' ($why + ' ' + $where)
        exit 1
    }
    Emit 'existing' 'ok' $where
}

# ---- place one point per plan row ------------------------------------------
$created = 0
$skipped = 0
$failed = 0
$seenNames = @()

for ($i = 0; $i -lt $points.Count; $i++) {
    $p = $points[$i]
    $tag = 'p' + ($i + 1)
    $wantName = ([string]$p.name).Trim()
    if ($Dedupe -and $wantName.Length -gt 0 -and $existing.ContainsKey($wantName)) {
        $skipped = $skipped + 1
        Emit ($tag + '-skip') 'ok' ('name=' + $wantName)
        continue
    }
    $ok = $false
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        if (-not (ArmPointType)) { Emit $tag 'fail' 'rearm-failed'; break }
        Mark ($tag + '.place')
        $place = ById 'aid_NewPointCalculationObject' 3000
        if ($place -eq $null) { Emit $tag 'fail' 'place-button-missing'; break }
        try { $place.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
        catch { Emit $tag 'fail' 'place-invoke-failed'; break }
        Start-Sleep -Milliseconds 1200

        # cycle the click spot: clicking the same place just re-selects the object
        $fx = 0.50 + ((($i * 7 + $attempt * 3) % 24) / 100.0)
        $fy = 0.44 + ((($i * 5 + $attempt * 2) % 18) / 100.0)
        Mark ($tag + '.click')
        if (-not (ClickCanvas $fx $fy)) { Emit $tag 'fail' 'foreground-not-dialux'; break }
        Start-Sleep -Milliseconds 1600
        [void](AnswerDialogs)
        [void](AnswerYesByName)
        Start-Sleep -Milliseconds 800

        Mark ($tag + '.verify-new')
        $nameEl = ById 'ObjectName' 2500
        $objNow = ReadVal $nameEl
        if ([string]::IsNullOrEmpty($objNow) -or ($seenNames -contains $objNow)) {
            # not an error yet: the retry clicks a different spot. Emitted as
            # p<N>-retry so it cannot be mistaken for "this point landed".
            Emit ($tag + '-retry') 'ok' ('no-new-object:' + $attempt + ':' + $objNow)
            continue
        }

        $xEl = ById 'Positioning_X' 2000
        $yEl = ById 'Positioning_Y' 1500
        $zEl = ById 'Positioning_Z' 1500
        if ($xEl -eq $null -or $yEl -eq $null -or $zEl -eq $null) {
            Emit $tag 'fail' 'controls-missing'
            break
        }

        Mark ($tag + '.write')
        $okX = SetValText $xEl ([string]$p.x)
        $okY = SetValText $yEl ([string]$p.y)
        $okZ = SetValText $zEl ([string]$p.z)
        if (-not [string]::IsNullOrEmpty([string]$p.name) -and $nameEl -ne $null) {
            [void](SetValText $nameEl ([string]$p.name))
        }
        # DIALux commits a field when focus leaves it
        $kick = ById 'ObjectDescription' 1500
        if ($kick -ne $null) { try { $kick.SetFocus() } catch { } }
        Start-Sleep -Milliseconds 900

        Mark ($tag + '.readback')
        $good = (ValueClose $xEl $p.x) -and (ValueClose $yEl $p.y) -and (ValueClose $zEl $p.z)
        $gotName = ReadVal $nameEl
        if ($good) {
            $created = $created + 1
            $seenNames += $gotName
            # A name that landed is "already there" for the rest of this plan too.
            if ($Dedupe -and $gotName.Trim().Length -gt 0) { $existing[$gotName.Trim()] = $true }
            Emit $tag 'ok' ("name=" + $gotName + " x=" + (ReadVal $xEl) + " y=" + (ReadVal $yEl) +
                            " z=" + (ReadVal $zEl))
            $ok = $true
            break
        }
        Emit $tag 'fail' ("readback-mismatch want=" + $p.x + "," + $p.y + "," + $p.z +
                          " got=" + (ReadVal $xEl) + "," + (ReadVal $yEl) + "," + (ReadVal $zEl))
        break
    }
    if (-not $ok) { $failed = $failed + 1 }
}

# ---- save ------------------------------------------------------------------
if ($Save) {
    Start-Sleep -Milliseconds 800
    Mark 'save.button'
    $saveBtn = ById 'Save' 4000
    if ($saveBtn -eq $null) {
        Emit 'save' 'fail' 'save-button-missing'
    } else {
        $invokeErr = ''
        try {
            $saveBtn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        } catch {
            # Invoke throwing does not prove the file was not written: evo writes,
            # then shows a dialog.  The title is the evidence, not the exception.
            $invokeErr = [string]$_.Exception.Message
        }
        # No title read before the Save: on 2026-12-08 two placements had just
        # landed and the pre-save title still had no '*', so "it was clean" is not
        # something this script can claim.  Only what the title says now counts.
        Start-Sleep -Milliseconds 1200
        [void](AnswerDialogs)
        [void](AnswerYesByName)
        Mark 'save.wait'
        $state = TitleDirty
        $sw = [Diagnostics.Stopwatch]::StartNew()
        while ($state -eq $true -and $sw.ElapsedMilliseconds -lt $SaveWaitMs) {
            [void](AnswerDialogs)
            Start-Sleep -Milliseconds 400
            $state = TitleDirty
        }
        if ($state -eq $false) {
            Emit 'save' 'ok' 'star-cleared'
        } elseif ($state -eq $true) {
            $why = 'still-dirty:' + (FrameTitle)
            if (-not [string]::IsNullOrEmpty($invokeErr)) {
                # Not a verdict of its own: the title is.  The text is folded in so
                # the diagnosis is not lost.
                $why = $why + ' (save-invoke-threw: ' + $invokeErr + ')'
            }
            Emit 'save' 'fail' $why
        } else {
            Emit 'save' 'fail' 'title-unreadable'
        }
    }
} else {
    Emit 'save' 'ok' 'skipped(no -Save switch)'
}

# Report what really landed, not what was requested.
if ($failed -eq 0) {
    Emit 'point-done' 'ok' ("created=" + $created + "/" + $points.Count + " skipped=" + $skipped)
} else {
    Emit 'point-done' 'fail' ("created=" + $created + "/" + $points.Count + " skipped=" + $skipped +
                              " failed=" + $failed)
}
