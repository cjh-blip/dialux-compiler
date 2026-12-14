# ASCII ONLY. Build one calculation surface per table inside a running DIALux evo.
#
# Verified 2026-12-07 on evo 14.1:
#   * placing needs ONE canvas click; afterwards Positioning_*/Size_*/Rotation_*/
#     ObjectName are all writable and read back exactly;
#   * Rotation_X MUST be 0. Writing 90 (or leaving it unset) leaves the plane
#     STANDING UP -- the saved CoordSys3D comes back as
#     origin,(1,0,0),(0,0,1),(0,-1,0), i.e. it spans world X and Z.
#     Horizontal is the identity basis: axis X,Y = (1,0,0),(0,1,0), normal (0,0,1).
#   * the object type ListItem must be re-armed before EVERY placement, and the
#     canvas click must move: clicking where surface 1 sits only re-selects it,
#     which is why an earlier batch "built 3, landed 1".
#
# Input (-PlanPath): {"surfaces":[{"name":"T-A","x":2.0,"y":3.5,"z":0.75,
#                                  "sx":3.0,"sy":1.6,"rx":0,"ry":0,"rz":0}, ...],
#                     "place_button":"aid_NewPointCalculationObject"}
# STEP contract: plan / nav / c<N> / c<N>-skip / save / surface-done
#
# -PlaceButton picks WHICH placement button creates the rectangle. Two exist:
#   aid_NewPointCalculationObject  tooltip "insert calculation element" -- the
#                                  GENERIC placement key (what the object type
#                                  ListItem above decided is what lands)
#   aid_NewRectCalculationObject   tooltip "draw rectangular calculation element"
# The default is the one verified on the real machine (2026-12-07: 12/12 surfaces,
# all horizontal, 850-1020 lx). The Rect button is SEMANTICALLY the right one but
# is UNVERIFIED: it is not known whether it still needs exactly ONE canvas click
# and whether it accepts the numeric size write-back afterwards. Do not flip the
# default without a real-machine run.
#
# -Save is judged by the frame title, not by "a dialog appeared": while the
# project is dirty the title carries a '*'. 2026-12-07 a dialog-timing race
# reported save fail after the file HAD been written; the title is the fact,
# the dialog is a guess. Dialogs are still answered, unchanged.
#
# Save contract (final, same wording as calc_points.ps1 -- one dialect both):
#   invoke Save -> poll the caption up to -SaveWaitMs:
#     star gone  -> "save ok detail=star-cleared"
#     star there -> "save fail still-dirty:<title>"
#     unreadable -> "save fail title-unreadable"
#     no button  -> "save fail save-button-missing"
# There is NO pre-save caption read: the coordinator's machine run proved that
# read can be stale, so "already clean" is a claim nobody can stand behind.
# The wait is ONE wall-clock budget (-SaveWaitMs, default 8000 ms), not a round
# count: each round costs ~3 s of dialog answering, so fixed rounds could stretch
# towards 180 s and get killed by Python's watchdog -- the receipt would then say
# only "timeout" and lose the verdict. Dialogs are answered only while dirty.
param(
    [Parameter(Mandatory = $true)][string]$PlanPath,
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [int]$TimeoutMs = 8000,
    [switch]$Save,
    [string]$StatePath = '',
    [string]$PlaceButton = 'aid_NewPointCalculationObject',
    [int]$SaveWaitMs = 8000
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class CS {
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, IntPtr e);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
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
if ([string]::IsNullOrWhiteSpace($PlaceButton)) { Fail 'plan' 'place-button-empty' }

# ---- find the process and the real frame ------------------------------------
if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    # Stale target pid: fall back to name lookup.
    if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
    $cands = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Sort-Object StartTime -Descending)
    $proc = $cands | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($proc -eq $null -and $cands.Count -gt 0) { $proc = $cands | Select-Object -First 1 }
}
if ($proc -eq $null) { Fail 'init' 'no-window-process' }

# UIA may expose only a 160x28 stub for a WMI-launched evo (2026-12-07 15:06:
# largest child had an EMPTY name and every ById afterwards failed). EnumWindows
# sees the real frame, so take the handle by title and go FromHandle.
$script:hit = [IntPtr]::Zero
$cb = [CS+EnumProc]{
    param($h, $l)
    $wp = 0
    [void][CS]::GetWindowThreadProcessId($h, [ref]$wp)
    if ($wp -eq $proc.Id -and [CS]::IsWindowVisible($h)) {
        $sb = New-Object System.Text.StringBuilder 512
        [void][CS]::GetWindowTextW($h, $sb, 512)
        if ($sb.ToString() -like '*DIALux evo*') { $script:hit = $h; return $false }
    }
    return $true
}
[void][CS]::EnumWindows($cb, [IntPtr]::Zero)
$main = $null
if ($script:hit -ne [IntPtr]::Zero) {
    try { $main = [System.Windows.Automation.AutomationElement]::FromHandle($script:hit) } catch { }
}
if ($main -eq $null) {
    $rootEl = [System.Windows.Automation.AutomationElement]::RootElement
    $pc2 = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
    $cands = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Children, $pc2)
    $best = $null; $area = -1
    foreach ($c in $cands) {
        try {
            $r = $c.Current.BoundingRectangle
            $a = [double]$r.Width * [double]$r.Height
            if ($a -gt $area) { $area = $a; $best = $c }
        } catch { }
    }
    $main = $best
}
if ($main -eq $null) { Fail 'init' 'main-window-not-found' }
$hMain = [IntPtr]::Zero
try { $hMain = [IntPtr]$main.Current.NativeWindowHandle } catch { }
if ($hMain -eq [IntPtr]::Zero) { $hMain = [IntPtr]$proc.MainWindowHandle }
$hFg = [CS]::GetForegroundWindow()
$tidFg = 0
if ($hFg -ne [IntPtr]::Zero) { [void][CS]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
[void][CS]::SetForegroundWindow($hMain)
Start-Sleep -Milliseconds 500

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
function FrameTitle() {
    # Read the caption straight from Win32: UIA caches Current.Name and we need
    # the value AFTER the save, not the one cached at boot.
    if ($hMain -eq [IntPtr]::Zero) { return '' }
    try {
        $sb = New-Object System.Text.StringBuilder 512
        [void][CS]::GetWindowTextW($hMain, $sb, 512)
        $t = $sb.ToString()
        if (-not [string]::IsNullOrEmpty($t)) { return $t }
    } catch { }
    try { return [string]$main.Current.Name } catch { return '' }
}
function TestTitleDirty([string]$t) {
    # '*' is the dirty marker. It normally trails the caption, but evo also shows
    # it inside the document part ("... [plan.evo*] - DIALux evo"), so look for it
    # anywhere: Windows forbids '*' in file names, so a star cannot be a literal.
    if ([string]::IsNullOrEmpty($t)) { return $false }
    return ($t.IndexOf('*') -ge 0)
}
function TestTitleClean([string]$t) {
    # a caption we could actually read and that carries no dirty marker
    if ([string]::IsNullOrEmpty($t)) { return $false }
    return (-not (TestTitleDirty $t))
}
function AnswerDialogs() {
    # "results will be invalid, continue?" -- only on the first geometry change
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
    # some dialogs expose the button only by Name, not by AutomationId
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
    # Refuse to click unless DIALux really owns the foreground: a stray click into
    # the user's desktop would be worse than a failed run.
    [void][CS]::ShowWindow($hMain, 3)
    Start-Sleep -Milliseconds 350
    [void][CS]::SetForegroundWindow($hMain)
    Start-Sleep -Milliseconds 650
    $fg = [CS]::GetForegroundWindow()
    $fpid = 0
    [void][CS]::GetWindowThreadProcessId($fg, [ref]$fpid)
    if ($fpid -ne $proc.Id) { return $false }
    $rb = $main.Current.BoundingRectangle
    $tx = [int]($rb.X + $rb.Width * $fx)
    $ty = [int]($rb.Y + $rb.Height * $fy)
    [void][CS]::SetCursorPos($tx, $ty)
    Start-Sleep -Milliseconds 200
    [CS]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 70
    [CS]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
    return $true
}

# ---- Chinese labels as char codes (keep this file pure ASCII) ----------------
$NM_CALC_TOOL = -join ([char[]]@(0x8BA1, 0x7B97, 0x5143, 0x4EF6))   # calc element
$NM_SURFACE   = -join ([char[]]@(0x8BA1, 0x7B97, 0x8868, 0x9762))   # calc surface
$NM_YES       = -join ([char[]]@(0x662F))                            # "yes"

# ---- read the plan ----------------------------------------------------------
if (-not (Test-Path -LiteralPath $PlanPath)) { Fail 'plan' 'plan-file-missing' }
$planText = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8
try { $plan = $planText | ConvertFrom-Json } catch { Fail 'plan' 'plan-json-invalid' }
$surfaces = @($plan.surfaces)
if ($surfaces.Count -eq 0) { Fail 'plan' 'no-surfaces' }
Emit 'plan' 'ok' ("count=" + $surfaces.Count + " place=" + $PlaceButton)

# ---- ensure calculation object tool is active, then arm calculation surface --
function EnsureCalcObjectTool() {
    if ((ById $PlaceButton 800) -ne $null) { return $true }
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
                if ((ById $PlaceButton 2500) -ne $null) { return $true }
            } catch { }
        }
    }
    $tb = $null
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Text)
    $all = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    for ($i = 0; $i -lt $all.Count; $i++) {
        try {
            if ([string]$all.Item($i).Current.Name -eq $NM_CALC_TOOL) { $tb = $all.Item($i); break }
        } catch { }
    }
    if ($tb -eq $null) { Emit 'nav' 'fail' 'calc-tool-tab-missing'; return $false }
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $tab = $walker.GetParent($walker.GetParent($tb))
    try { $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() }
    catch { Emit 'nav' 'fail' 'tab-select-failed'; return $false }
    Start-Sleep -Milliseconds 1600
    return $true
}

function ArmSurfaceType() {
    if (-not (EnsureCalcObjectTool)) { return $false }
    $liCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $lis = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $liCond)
    for ($i = 0; $i -lt $lis.Count; $i++) {
        $li = $lis.Item($i)
        try {
            if ([string]$li.Current.Name -eq $NM_SURFACE) {
                $li.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                Start-Sleep -Milliseconds 700
                return $true
            }
        } catch { }
    }
    Emit 'nav' 'fail' 'surface-type-item-missing'
    return $false
}

Mark 'nav'
if (-not (ArmSurfaceType)) { exit 1 }
Emit 'nav' 'ok'

# ---- build one surface per plan row ----------------------------------------
$created = 0
$failed = 0
$seenNames = @()

for ($i = 0; $i -lt $surfaces.Count; $i++) {
    $s = $surfaces[$i]
    $tag = 'c' + ($i + 1)
    $ok = $false
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        # re-arm every time: after the first placement DIALux no longer
        # guarantees the object type is still selected
        if (-not (ArmSurfaceType)) { break }
        Mark ($tag + '.place')
        $place = ById $PlaceButton 3000
        if ($place -eq $null) { Emit $tag 'fail' ('place-button-missing:' + $PlaceButton); break }
        try { $place.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
        catch { Emit $tag 'fail' 'place-invoke-failed'; break }
        Start-Sleep -Milliseconds 1200

        # cycle the click spot: the same point re-selects the previous surface
        $fx = 0.50 + ((($i * 7 + $attempt * 3) % 24) / 100.0)
        $fy = 0.44 + ((($i * 5 + $attempt * 2) % 18) / 100.0)
        Mark ($tag + '.click')
        if (-not (ClickCanvas $fx $fy)) { Emit $tag 'fail' 'foreground-not-dialux'; break }
        Start-Sleep -Milliseconds 1700
        [void](AnswerDialogs)
        [void](AnswerYesByName)
        Start-Sleep -Milliseconds 900

        Mark ($tag + '.verify-new')
        $nameEl = ById 'ObjectName' 2500
        $objNow = ReadVal $nameEl
        if ([string]::IsNullOrEmpty($objNow) -or ($seenNames -contains $objNow)) {
            # not an error yet: the retry below clicks a different spot. Emitted as
            # c<N>-retry so it cannot be mistaken for "this surface landed".
            Emit ($tag + '-retry') 'ok' ('no-new-object:' + $attempt + ':' + $objNow)
            continue
        }

        $xEl = ById 'Positioning_X' 2000
        $yEl = ById 'Positioning_Y' 1500
        $zEl = ById 'Positioning_Z' 1500
        $sxEl = ById 'Size_X' 1500
        $syEl = ById 'Size_Y' 1500
        $rxEl = ById 'Rotation_X' 1500
        if ($xEl -eq $null -or $yEl -eq $null -or $sxEl -eq $null -or $syEl -eq $null) {
            Emit $tag 'fail' 'controls-missing'
            break
        }

        Mark ($tag + '.write')
        $okX = SetValText $xEl ([string]$s.x)
        $okY = SetValText $yEl ([string]$s.y)
        $okZ = SetValText $zEl ([string]$s.z)
        $okSX = SetValText $sxEl ([string]$s.sx)
        $okSY = SetValText $syEl ([string]$s.sy)
        # Rotation_X = 0 is what makes the plane horizontal; never omit it
        $okRX = SetValText $rxEl '0.000'
        $ryEl = ById 'Rotation_Y' 1200
        $rzEl = ById 'Rotation_Z' 1200
        if ($ryEl -ne $null) { [void](SetValText $ryEl '0.000') }
        if ($rzEl -ne $null) { [void](SetValText $rzEl '0.000') }
        if (-not [string]::IsNullOrEmpty([string]$s.name) -and $nameEl -ne $null) {
            [void](SetValText $nameEl ([string]$s.name))
        }
        # DIALux commits a field when focus leaves it
        $kick = ById 'ObjectDescription' 1500
        if ($kick -ne $null) { try { $kick.SetFocus() } catch { } }
        Start-Sleep -Milliseconds 900

        Mark ($tag + '.readback')
        $good = (ValueClose $xEl $s.x) -and (ValueClose $yEl $s.y) -and
                (ValueClose $sxEl $s.sx) -and (ValueClose $syEl $s.sy)
        if ($zEl -ne $null) { $good = $good -and (ValueClose $zEl $s.z) }
        if ($rxEl -ne $null) { $good = $good -and (ValueClose $rxEl 0.0) }
        $gotName = ReadVal $nameEl
        if ($good) {
            $created = $created + 1
            $seenNames += $gotName
            Emit $tag 'ok' ("name=" + $gotName + " x=" + (ReadVal $xEl) + " y=" + (ReadVal $yEl) +
                            " z=" + (ReadVal $zEl) + " sx=" + (ReadVal $sxEl) +
                            " sy=" + (ReadVal $syEl) + " rx=" + (ReadVal $rxEl))
            $ok = $true
            break
        }
        Emit $tag 'fail' ("readback-mismatch want=" + $s.x + "," + $s.y + "," + $s.z +
                          "," + $s.sx + "," + $s.sy + " got=" + (ReadVal $xEl) + "," +
                          (ReadVal $yEl) + "," + (ReadVal $zEl) + "," + (ReadVal $sxEl) + "," +
                          (ReadVal $syEl) + " rx=" + (ReadVal $rxEl))
        break
    }
    if (-not $ok) { $failed = $failed + 1 }
}

# ---- save ------------------------------------------------------------------
# Judged by the frame title, not by whether a dialog got answered. 2026-12-07 the
# dialog answering raced and the run said "save fail" although the file HAD been
# written: the title is the fact, the dialog is a guess.
#
# Contract (final, same wording as calc_points.ps1):
#   invoke Save, then poll the caption for up to -SaveWaitMs
#     no '*'     -> 'save ok star-cleared'
#     '*' there  -> 'save fail still-dirty:<title>'
#     no caption -> 'save fail title-unreadable'
#     no button  -> 'save fail save-button-missing'
# There is NO pre-save caption read: the coordinator's machine run showed that
# read can be stale, so an "already clean" claim built on it is unsupportable. A
# thrown Invoke is not a verdict either -- its text is folded into still-dirty.
if ($Save) {
    Start-Sleep -Milliseconds 800
    Mark 'save.button'
    $saveBtn = ById 'Save' 4000
    $saveErr = ''
    if ($saveBtn -eq $null) {
        Emit 'save' 'fail' 'save-button-missing'
    } else {
        try {
            $saveBtn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        } catch {
            # not a verdict: 2026-12-07 this exact path reported save fail after a
            # real write. Keep the text, let the title decide.
            $saveErr = $_.Exception.Message
        }
        # dialogs answered exactly as before, just no longer used as the verdict
        Start-Sleep -Milliseconds 3200
        [void](AnswerDialogs)
        [void](AnswerYesByName)
        Mark 'save.wait-clear'
        # Each round reads the caption FIRST (cheap) and only answers dialogs
        # while the title is still dirty. Wall clock, one total budget: a fixed
        # round count could outlive Python's watchdog and lose the verdict.
        $title = ''
        $cleared = $false
        $sw = [Diagnostics.Stopwatch]::StartNew()
        while ($true) {
            $title = FrameTitle
            if (TestTitleClean $title) { $cleared = $true; break }
            if ($sw.ElapsedMilliseconds -ge $SaveWaitMs) { break }
            [void](AnswerDialogs)
            [void](AnswerYesByName)
            Start-Sleep -Milliseconds 400
        }
        if ($cleared) {
            Emit 'save' 'ok' 'star-cleared'
        } elseif ([string]::IsNullOrEmpty($title)) {
            # no caption at all: say we could not look, do not invent a verdict
            Emit 'save' 'fail' 'title-unreadable'
        } else {
            $why = ''
            if (-not [string]::IsNullOrEmpty($saveErr)) { $why = ' (invoke-threw: ' + $saveErr + ')' }
            Emit 'save' 'fail' ('still-dirty:' + $title + $why)
        }
    }
} else {
    Emit 'save' 'ok' 'skipped(no -Save switch)'
}

# Report what really landed, not what was requested: they differ exactly when
# something failed, which is when the number matters.
if ($failed -eq 0) {
    Emit 'surface-done' 'ok' ("created=" + $created + "/" + $surfaces.Count)
} else {
    Emit 'surface-done' 'fail' ("created=" + $created + "/" + $surfaces.Count + " failed=" + $failed)
}
