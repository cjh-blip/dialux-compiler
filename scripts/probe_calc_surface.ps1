# probe_calc_surface.ps1 -- 2026-12-07 verified: build calculation surfaces on a DIALux room.
#
# WHY: "one table = one calculation surface" was believed impossible because the
# SOP said there is no coordinate input. That was wrong: you must click the canvas
# once to place the object, AFTER which Positioning_* and Size_* accept values.
#
# PREREQUISITE: DIALux already running (launch via WMI, never Popen) with a room
# project open. This script does NOT launch DIALux and does NOT save the project.
#
# PURE-ASCII RULE: every Chinese element name is built from char codes at runtime.
# PS 5.1 reads a BOM-less .ps1 as GBK; raw CJK in comments/strings breaks braces.

param([switch]$Save)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class CSU {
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

# Find the real main window by TITLE, not by UIA tree shape.
# UIA reports only a 160x28 stub for this pid on some launches (2026-12-07 15:06:
# largest child had an empty name, every ById call then failed), while EnumWindows
# sees "…room_probe.evo* - DIALux evo 14.1  (64-Bit)" just fine. So: EnumWindows
# first, AutomationElement.FromHandle second, largest-area UIA child only as a
# last resort.
function GetMainWindow([int]$targetPid) {
    $script:hit = [IntPtr]::Zero
    $cb = [CSU+EnumProc]{
        param($h, $l)
        $wp = 0
        [void][CSU]::GetWindowThreadProcessId($h, [ref]$wp)
        if ($wp -eq $targetPid -and [CSU]::IsWindowVisible($h)) {
            $sb = New-Object System.Text.StringBuilder 512
            [void][CSU]::GetWindowTextW($h, $sb, 512)
            if ($sb.ToString() -like "*DIALux evo*") { $script:hit = $h; return $false }
        }
        return $true
    }
    [void][CSU]::EnumWindows($cb, [IntPtr]::Zero)
    if ($script:hit -ne [IntPtr]::Zero) {
        try { return [System.Windows.Automation.AutomationElement]::FromHandle($script:hit) }
        catch { Write-Output ("  FromHandle failed: " + $_.Exception.Message) }
    }
    $rootEl = [System.Windows.Automation.AutomationElement]::RootElement
    $pc2 = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $targetPid)
    $cands2 = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Children, $pc2)
    $best = $null; $area = -1
    foreach ($c in $cands2) {
        try {
            $r = $c.Current.BoundingRectangle
            $a = [double]$r.Width * [double]$r.Height
            if ($a -gt $area) { $area = $a; $best = $c }
        } catch { }
    }
    return $best
}

# ---- Chinese names as char codes (keep file pure ASCII) ----
$NM_CALC_TOOL  = -join ([char[]]@(0x8BA1, 0x7B97, 0x5143, 0x4EF6))              # calc element
$NM_SURFACE    = -join ([char[]]@(0x8BA1, 0x7B97, 0x8868, 0x9762))              # calc surface
$NM_YES        = -join ([char[]]@(0x662F))                                       # "yes"
$NM_CALC_START = -join ([char[]]@(0x8BA1, 0x7B97))                               # "calc"

$p = Get-Process -Name "DIALux_x64" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Output "FAIL no-dialux-process"; exit 1 }
$win = GetMainWindow $p.Id
if ($win -eq $null) { Write-Output "FAIL no-main-window"; exit 1 }
$winName = ""
try { $winName = [string]$win.Current.Name } catch { }
Write-Output ("window=" + $winName)
if ([string]::IsNullOrEmpty($winName)) { Write-Output "FAIL main-window-has-no-name"; exit 1 }

function ById($w, $id) {
    return $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)))
}
function ByNameClass($w, $name, $cls) {
    $all = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $e = $all.Item($i)
        try { if ([string]$e.Current.Name -eq $name -and [string]$e.Current.ClassName -eq $cls) { return $e } } catch {}
    }
    return $null
}
function ReadVal($w, $id) {
    $e = ById $w $id
    if (-not $e) { return "MISSING" }
    try { return $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { return "READERR" }
}
function SetVal($w, $id, $val) {
    $e = ById $w $id
    if (-not $e) { Write-Output ("  MISSING " + $id); return }
    try { $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue([string]$val) }
    catch { Write-Output ("  SETFAIL " + $id + " : " + $_) }
}
function DismissYes($w) {
    # "results will be invalid" modal; only appears the first time geometry changes
    for ($k = 0; $k -lt 8; $k++) {
        $bs = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants,
            (New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Button)))
        for ($i = 0; $i -lt $bs.Count; $i++) {
            $b = $bs.Item($i)
            try {
                if ([string]$b.Current.Name -eq $NM_YES) {
                    $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                    Start-Sleep -Milliseconds 1400
                    return $true
                }
            } catch {}
        }
        Start-Sleep -Milliseconds 350
    }
    return $false
}
function ClickCanvas($w, [double]$fx = 0.62, [double]$fy = 0.55) {
    # Rule: re-sample foreground right before clicking; refuse if not DIALux.
    [void][CSU]::ShowWindow($w.Current.NativeWindowHandle, 3)
    Start-Sleep -Milliseconds 400
    [void][CSU]::SetForegroundWindow($w.Current.NativeWindowHandle)
    Start-Sleep -Milliseconds 700
    $fg = [CSU]::GetForegroundWindow()
    $fpid = 0
    [void][CSU]::GetWindowThreadProcessId($fg, [ref]$fpid)
    if ($fpid -ne $p.Id) { Write-Output "  ABORT foreground-not-dialux"; return $false }
    $rb = $w.Current.BoundingRectangle
    $tx = [int]($rb.X + $rb.Width * $fx)
    $ty = [int]($rb.Y + $rb.Height * $fy)
    [void][CSU]::SetCursorPos($tx, $ty)
    Start-Sleep -Milliseconds 250
    [CSU]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 80
    [CSU]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
    return $true
}

# 1) switch to the calc-element mode tab
$tb = ByNameClass $win $NM_CALC_TOOL "TextBlock"
if (-not $tb) { Write-Output "FAIL calc-tool-tab-not-found"; exit 1 }
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$tab = $walker.GetParent($walker.GetParent($tb))
try { $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() }
catch { Write-Output "FAIL tab-select"; exit 1 }
Start-Sleep -Seconds 3
Write-Output ("mode-tab=" + $tab.Current.Name)

# 2) pick the "surface" object type in the left column
$liCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::ListItem)
$lis = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $liCond)
$typeItem = $null
for ($i = 0; $i -lt $lis.Count; $i++) {
    $li = $lis.Item($i)
    try { if ([string]$li.Current.Name -eq $NM_SURFACE) { $typeItem = $li; break } } catch {}
}
if (-not $typeItem) { Write-Output "FAIL surface-type-item-not-found"; exit 1 }
try { $typeItem.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() }
catch { Write-Output "FAIL type-select"; exit 1 }
Start-Sleep -Milliseconds 800
Write-Output "type=surface selected"

# 3) build one surface per row
#
# Two things learned the hard way on 2026-12-07 (3 built, only 1 landed):
#   1. the object type ListItem must be re-selected before EVERY placement --
#      after the first object DIALux no longer guarantees the type is armed;
#   2. the canvas click must move. Clicking where surface 1 just sits only
#      SELECTS it, so the following writes move surface 1 instead of creating 2.
# So: re-arm, click a DIFFERENT spot, then prove a NEW object appeared by
# reading ObjectName before writing anything. No proof -> no write.
$tables = @(
    @{ n = "T-A"; x = 2.0; y = 3.5; z = 0.75; sx = 3.0; sy = 1.6; fx = 0.62; fy = 0.50 },
    @{ n = "T-B"; x = 6.5; y = 3.5; z = 0.75; sx = 3.0; sy = 1.6; fx = 0.74; fy = 0.56 },
    @{ n = "T-C"; x = 2.0; y = 6.2; z = 0.75; sx = 3.0; sy = 1.6; fx = 0.52; fy = 0.62 }
)
$built = @()
$okAll = $true

function ArmSurfaceType($w) {
    $tb = ByNameClass $w $NM_CALC_TOOL "TextBlock"
    if (-not $tb) { Write-Output "  rearm: calc-tool-tab-missing"; return $false }
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $tab = $walker.GetParent($walker.GetParent($tb))
    try { $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() }
    catch { Write-Output "  rearm: tab-select-failed"; return $false }
    Start-Sleep -Milliseconds 1500
    $liCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $lis = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $liCond)
    for ($i = 0; $i -lt $lis.Count; $i++) {
        $li = $lis.Item($i)
        try {
            if ([string]$li.Current.Name -eq $NM_SURFACE) {
                $li.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                Start-Sleep -Milliseconds 700
                return $true
            }
        } catch {}
    }
    Write-Output "  rearm: surface-type-item-not-found"
    return $false
}

function ValueClose($w, [string]$id, [double]$want) {
    $got = ReadVal $w $id
    $num = 0.0
    if (-not [double]::TryParse([string]$got, [ref]$num)) { return $false }
    return ([math]::Abs($num - $want) -le 0.001)
}

foreach ($t in $tables) {
    Write-Output ("=== build " + $t.n)
    $created = $false
    foreach ($attempt in 1..2) {
        if (-not (ArmSurfaceType $win)) { break }
        $place = ById $win "aid_NewPointCalculationObject"
        if (-not $place) { Write-Output "FAIL place-button-missing"; break }
        try { $place.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
        catch { Write-Output "  invoke-failed" }
        Start-Sleep -Milliseconds 1200
        $fx = $t.fx + (0.04 * ($attempt - 1))
        $fy = $t.fy - (0.05 * ($attempt - 1))
        if (-not (ClickCanvas $win $fx $fy)) { break }
        Start-Sleep -Milliseconds 1700
        [void](DismissYes $win)
        Start-Sleep -Milliseconds 900
        $objBefore = ReadVal $win "ObjectName"
        $isNew = ($objBefore -ne "MISSING") -and ($objBefore -ne "") -and ($built -notcontains $objBefore)
        Write-Output ("  attempt=" + $attempt + " obj=" + $objBefore + " new=" + $isNew)
        if (-not $isNew) { continue }

        SetVal $win "Positioning_X" ("{0:F3}" -f $t.x)
        SetVal $win "Positioning_Y" ("{0:F3}" -f $t.y)
        SetVal $win "Size_X"        ("{0:F3}" -f $t.sx)
        SetVal $win "Size_Y"        ("{0:F3}" -f $t.sy)
        # Orientation MUST be written explicitly: a fresh surface takes whatever the
        # placement click implied, and on 2026-12-07 that produced VERTICAL planes.
        # VERIFIED FROM THE SAVED FILE, not guessed: with Rotation_X=90 the stored
        # CoordSys3D was origin,(1,0,0),(0,0,1),(0,-1,0) -- the plane spans world X
        # and Z, i.e. it stands upright with its normal pointing sideways.
        # Rotation_X=0 gives the identity basis: plane spans X,Y, normal +Z.
        # (docs/calc_surface_automation_20261207.md claimed "90 = horizontal";
        #  that number was read off the field without checking the axes. Wrong.)
        SetVal $win "Rotation_X"    "0.000"
        SetVal $win "Rotation_Y"    "0.000"
        SetVal $win "Rotation_Z"    "0.000"
        SetVal $win "Positioning_Z" ("{0:F3}" -f $t.z)
        SetVal $win "ObjectName"    $t.n
        $kick = ById $win "ObjectDescription"
        if ($kick) { try { $kick.SetFocus() } catch {} }
        Start-Sleep -Milliseconds 900

        $okRb = (ValueClose $win "Positioning_X" $t.x) -and
                (ValueClose $win "Positioning_Y" $t.y) -and
                (ValueClose $win "Positioning_Z" $t.z) -and
                (ValueClose $win "Size_X" $t.sx) -and
                (ValueClose $win "Size_Y" $t.sy) -and
                (ValueClose $win "Rotation_X" 0.0)
        $built += $t.n
        Write-Output ("  readback name=" + (ReadVal $win "ObjectName") +
                      " X=" + (ReadVal $win "Positioning_X") +
                      " Y=" + (ReadVal $win "Positioning_Y") +
                      " Z=" + (ReadVal $win "Positioning_Z") +
                      " SX=" + (ReadVal $win "Size_X") +
                      " SY=" + (ReadVal $win "Size_Y") +
                      " RX=" + (ReadVal $win "Rotation_X"))
        Write-Output ("  OBJ " + $t.n + " created=true readback_ok=" + $okRb)
        if (-not $okRb) { $okAll = $false }
        $created = $true
        break
    }
    if (-not $created) {
        $okAll = $false
        Write-Output ("  OBJ " + $t.n + " created=false")
        Write-Output "FAIL batch-surface-creation"
        break
    }
}
Write-Output ("SUMMARY built=" + $built.Count + "/" + $tables.Count + " ok=" + $okAll)

if ($Save) {
    # Only for throwaway project copies: the probe normally leaves the project dirty
    # so a real project can never be altered by accident.
    Start-Sleep -Milliseconds 800
    $saveBtn = ById $win "Save" 4000
    if ($saveBtn -eq $null) {
        Write-Output "SAVE fail button-missing"
    } else {
        try {
            $saveBtn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            Start-Sleep -Milliseconds 3000
            [void](DismissYes $win)
            Write-Output "SAVE ok"
        } catch {
            Write-Output ("SAVE fail " + $_.Exception.Message)
        }
    }
} else {
    Write-Output "done (project NOT saved)"
}
